"""Celery tasks. Each phase is ONE task that walks its eligible categories
sequentially, catching per-category errors so one bad category doesn't
abort the whole job (see CrawlJobCategory for the per-category record)."""
from __future__ import annotations

import logging

from django.utils import timezone

from catalog.models import STATUS_PENDING, Category, Store
from crawlers.registry import get_crawler
from pricepulse.celery import app

from . import services
from .models import CrawlJob, CrawlJobCategory

log = logging.getLogger("jobs.tasks")


def _start(job: CrawlJob) -> None:
    job.status = CrawlJob.STATUS_RUNNING
    job.started_at = timezone.now()
    job.save(update_fields=["status", "started_at"])


def _finish(job: CrawlJob) -> None:
    if job.categories_failed == 0:
        job.status = CrawlJob.STATUS_SUCCEEDED
    elif job.categories_done > 0:
        job.status = CrawlJob.STATUS_PARTIAL
    else:
        job.status = CrawlJob.STATUS_FAILED
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "finished_at"])
    log.info("job %s finished: %s (%s)", job.pk, job.status, job.progress_display)


def _record_success(job: CrawlJob, category: Category, counters: dict) -> None:
    CrawlJobCategory.objects.update_or_create(
        job=job, category=category,
        defaults={
            "status": CrawlJobCategory.STATUS_SUCCEEDED,
            "pages_scraped": counters.get("pages_scraped", 0),
            "products_seen": counters.get("products_seen", 0),
            "history_rows": counters.get("history_rows", 0),
            "finished_at": timezone.now(),
        },
    )
    CrawlJob.objects.filter(pk=job.pk).update(categories_done=job.categories_done + 1,
                                               categories_total=job.categories_total + 1)
    job.refresh_from_db(fields=["categories_done", "categories_total"])


def _record_failure(job: CrawlJob, category: Category, error: str) -> None:
    CrawlJobCategory.objects.update_or_create(
        job=job, category=category,
        defaults={
            "status": CrawlJobCategory.STATUS_FAILED,
            "error": error[:4000],
            "finished_at": timezone.now(),
        },
    )
    CrawlJob.objects.filter(pk=job.pk).update(categories_failed=job.categories_failed + 1,
                                               categories_total=job.categories_total + 1)
    job.refresh_from_db(fields=["categories_failed", "categories_total"])


# --------------------------------------------------------------------------- #
@app.task(name="jobs.run_discover_job", bind=True, max_retries=0)
def run_discover_job(self, job_id: int) -> dict:
    job = CrawlJob.objects.select_related("store").get(pk=job_id)
    _start(job)
    crawler = get_crawler(job.store)
    try:
        for dc in crawler.seed_categories():
            services.upsert_discovered_pending(job.store, dc)

        while True:
            category = (
                Category.objects.filter(store=job.store, status=STATUS_PENDING)
                .order_by("depth", "id")
                .first()
            )
            if category is None:
                break
            CrawlJobCategory.objects.update_or_create(
                job=job, category=category,
                defaults={"status": CrawlJobCategory.STATUS_RUNNING, "started_at": timezone.now()},
            )
            try:
                result = crawler.discover_category(category.code)
                n_nodes = services.ingest_discovery_result(job.store, category, result)
                _record_success(job, category, {"products_seen": n_nodes})
            except Exception as exc:  # noqa: BLE001 - resilient per-category
                log.warning("discover failed for %s: %s", category.code, exc)
                services.mark_discovery_error(category, str(exc))
                _record_failure(job, category, str(exc))
    finally:
        crawler.close()
    _finish(job)
    return {"job_id": job.pk, "status": job.status}


@app.task(name="jobs.run_listing_job", bind=True, max_retries=0)
def run_listing_job(self, job_id: int) -> dict:
    job = CrawlJob.objects.select_related("store").get(pk=job_id)
    _start(job)
    crawler = get_crawler(job.store)
    try:
        selected_ids = list(job.categories.values_list("pk", flat=True))
        categories = list(services.eligible_categories_for_listing(
            job.store, job.scope, selected_ids, job.rescrape, services.MAX_LISTING_PAGES * 50,
        ))
        log.info("job %s: %d eligible categories", job.pk, len(categories))
        for category in categories:
            if job.rescrape:
                category.last_scraped_page = 0
            CrawlJobCategory.objects.update_or_create(
                job=job, category=category,
                defaults={"status": CrawlJobCategory.STATUS_RUNNING, "started_at": timezone.now()},
            )
            try:
                counters = services.scrape_category_pages(crawler, category)
                _record_success(job, category, counters)
            except Exception as exc:  # noqa: BLE001 - resilient per-category
                log.warning("listing scrape failed for %s: %s", category.code, exc)
                _record_failure(job, category, str(exc))
    finally:
        crawler.close()
    _finish(job)
    return {"job_id": job.pk, "status": job.status}


@app.task(name="jobs.run_pdp_job", bind=True, max_retries=0)
def run_pdp_job(self, job_id: int) -> dict:
    job = CrawlJob.objects.select_related("store").get(pk=job_id)
    _start(job)
    crawler = get_crawler(job.store)
    try:
        selected_ids = list(job.categories.values_list("pk", flat=True))
        categories = list(services.eligible_categories_for_pdp(job.store, job.scope, selected_ids))
        log.info("job %s: %d eligible categories for PDP", job.pk, len(categories))
        for category in categories:
            CrawlJobCategory.objects.update_or_create(
                job=job, category=category,
                defaults={"status": CrawlJobCategory.STATUS_RUNNING, "started_at": timezone.now()},
            )
            try:
                counters = services.enrich_category(crawler, category)
                _record_success(job, category, {"products_seen": counters["enriched"]})
            except Exception as exc:  # noqa: BLE001 - resilient per-category
                log.warning("pdp enrich failed for %s: %s", category.code, exc)
                _record_failure(job, category, str(exc))
    finally:
        crawler.close()
    _finish(job)
    return {"job_id": job.pk, "status": job.status}


_PHASE_TASKS = {
    CrawlJob.PHASE_DISCOVER: run_discover_job,
    CrawlJob.PHASE_LISTING: run_listing_job,
    CrawlJob.PHASE_PDP: run_pdp_job,
}


@app.task(name="jobs.launch_crawl_job")
def launch_crawl_job(store_slug: str, phase: str = CrawlJob.PHASE_LISTING,
                      scope: str = CrawlJob.SCOPE_MONITORED, rescrape: bool | None = None) -> dict:
    """Convenience entry point for django-celery-beat: create a CrawlJob and
    run it. Point a PeriodicTask at this task with kwargs e.g.
    {"store_slug": "noon", "phase": "listing", "scope": "monitored"}.

    `rescrape` defaults to True for scope='monitored' (a recurring price
    check should always re-read prices) and False otherwise (a bulk
    one-time collection should skip categories it already fully paged).
    """
    store = Store.objects.get(slug=store_slug)
    if rescrape is None:
        rescrape = scope == CrawlJob.SCOPE_MONITORED
    job = CrawlJob.objects.create(
        store=store, phase=phase, scope=scope, rescrape=rescrape,
        triggered_by=CrawlJob.TRIGGER_SCHEDULED,
    )
    task = _PHASE_TASKS[phase]
    task.delay(job.pk)
    return {"job_id": job.pk}
