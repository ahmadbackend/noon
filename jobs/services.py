"""Persistence / orchestration helpers used by jobs/tasks.py.

This is where the original scrape_products.py / discover_categories.py /
enrich_products.py persistence logic lives now, rewritten against the Django
ORM and the generic `crawlers.base` dataclasses instead of being noon-specific.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from django.db import transaction
from django.db.models import F, Q, QuerySet
from django.utils import timezone

from catalog.models import (
    STATUS_ERROR,
    STATUS_FETCHED,
    STATUS_PENDING,
    Category,
    ChildProduct,
    PriceSnapshot,
    Product,
    ProductCategory,
    Store,
)
from crawlers.base import CategoryDiscoveryResult, DiscoveredCategory, PdpResult, ProductHit

log = logging.getLogger("jobs.services")

# noon caps its catalog API at 10 pages regardless of nbHits; any crawler
# plugin with a similar cap should respect it via this same constant.
MAX_LISTING_PAGES = 10


# --------------------------------------------------------------------------- #
# Discovery ingestion
# --------------------------------------------------------------------------- #
def upsert_discovered_pending(store: Store, dc: DiscoveredCategory) -> Category:
    """Insert/refresh tree metadata for a discovered node. Never regresses
    an existing category's status/totals (mirrors the original
    `upsert_tree_nodes`)."""
    category, created = Category.objects.get_or_create(
        store=store, code=dc.code,
        defaults={
            "external_id": dc.external_id,
            "external_parent_id": dc.external_parent_id,
            "name": dc.name,
            "url": dc.url,
            "api_url": dc.api_url,
            "depth": dc.depth,
            "is_leaf": dc.is_leaf,
            "status": STATUS_PENDING,
        },
    )
    if not created:
        Category.objects.filter(pk=category.pk).update(
            external_id=dc.external_id or category.external_id,
            external_parent_id=dc.external_parent_id or category.external_parent_id,
            name=dc.name or category.name,
            url=dc.url or category.url,
            api_url=dc.api_url or category.api_url,
            depth=dc.depth if dc.depth is not None else category.depth,
            is_leaf=dc.is_leaf if dc.is_leaf is not None else category.is_leaf,
        )
    return category


def ingest_discovery_result(store: Store, category: Category, result: CategoryDiscoveryResult) -> int:
    """Record a category's own totals + upsert every node in its facet tree.
    Returns the number of tree nodes processed."""
    Category.objects.filter(pk=category.pk).update(
        canonical_url=result.canonical_url or category.canonical_url,
        total_products=result.total_products,
        total_pages=result.total_pages,
        status=STATUS_FETCHED,
        error=None,
    )
    for node in result.tree_nodes:
        upsert_discovered_pending(store, node)
    return len(result.tree_nodes)


def mark_discovery_error(category: Category, message: str) -> None:
    Category.objects.filter(pk=category.pk).update(status=STATUS_ERROR, error=message[:2000])


# --------------------------------------------------------------------------- #
# Listing (product) eligibility + ingestion
# --------------------------------------------------------------------------- #
def eligible_categories_for_listing(store: Store, scope: str, selected_ids, rescrape: bool,
                                     max_products: int) -> QuerySet[Category]:
    qs = Category.objects.filter(
        store=store, status=STATUS_FETCHED,
        total_products__isnull=False, total_products__gt=0,
        total_products__lte=max_products,
    )
    if scope == "monitored":
        qs = qs.filter(is_monitored=True)
    elif scope == "selected":
        qs = qs.filter(pk__in=selected_ids)
    if not rescrape:
        qs = qs.filter(Q(last_scraped_page=0) | Q(last_scraped_page__lt=F("total_pages")))
    return qs.order_by("-total_products")


def eligible_categories_for_pdp(store: Store, scope: str, selected_ids) -> QuerySet[Category]:
    qs = Category.objects.filter(store=store, status=STATUS_FETCHED, pdp_done=False)
    if scope == "monitored":
        qs = qs.filter(is_monitored=True)
    elif scope == "selected":
        qs = qs.filter(pk__in=selected_ids)
    return qs.filter(product_categories__isnull=False).distinct().order_by("total_products")


_PROMO_SNAPSHOT_FIELDS = ("price", "sale_price", "is_buyable", "offer_code", "promo")


def _snapshot_sig(s: dict[str, Any]) -> str:
    return json.dumps([s.get(k) for k in _PROMO_SNAPSHOT_FIELDS], sort_keys=True,
                       ensure_ascii=False, default=str)


@transaction.atomic
def persist_hits(store: Store, category: Category, hits: list[ProductHit]) -> tuple[int, int]:
    """Upsert products + category links; append a PriceSnapshot only when it
    changed. Returns (products_seen, history_rows_written)."""
    from alerts.services import evaluate_price_alerts

    history_rows = 0
    last_sku = None
    for hit in hits:
        product, _ = Product.objects.update_or_create(
            store=store, sku_config=hit.sku_config,
            defaults={k: v for k, v in hit.fields.items() if k != "sku_config"},
        )
        ProductCategory.objects.update_or_create(
            product=product, category=category, defaults={"is_ad": hit.is_ad},
        )

        last = product.history.order_by("-scraped_at").first()
        changed = last is None or _snapshot_sig({
            "price": last.price, "sale_price": last.sale_price,
            "is_buyable": last.is_buyable, "offer_code": last.offer_code,
            "promo": last.promo,
        }) != _snapshot_sig(hit.snapshot)

        if changed:
            snapshot = PriceSnapshot.objects.create(product=product, **hit.snapshot)
            history_rows += 1
            if last is not None:
                evaluate_price_alerts(product, snapshot)
        last_sku = hit.sku_config

    if last_sku:
        Category.objects.filter(pk=category.pk).update(last_scraped_product=last_sku)
    return len(hits), history_rows


def scrape_category_pages(crawler, category: Category) -> dict:
    """Scrape every remaining page of one category. Resumable via
    category.last_scraped_page unless the caller already reset it."""
    pages = min(category.total_pages or 1, MAX_LISTING_PAGES)
    start = category.last_scraped_page + 1 if category.last_scraped_page < pages else pages + 1
    total_hits = 0
    total_history = 0
    for page in range(start, pages + 1):
        result = crawler.fetch_category_page(category.code, page)
        n_hits, n_hist = persist_hits(category.store, category, result.hits)
        total_hits += n_hits
        total_history += n_hist
        Category.objects.filter(pk=category.pk).update(last_scraped_page=page)
        category.last_scraped_page = page
    return {
        "pages_scraped": max(0, pages - start + 1),
        "products_seen": total_hits,
        "history_rows": total_history,
    }


# --------------------------------------------------------------------------- #
# PDP enrichment
# --------------------------------------------------------------------------- #
@transaction.atomic
def persist_pdp(product: Product, result: PdpResult) -> None:
    for field, value in result.fields.items():
        if field == "image_urls" and not value:
            continue
        setattr(product, field, value)
    product.pdp_scraped_at = timezone.now()
    product.save()

    for v in result.variants:
        if not v.get("sku"):
            continue
        ChildProduct.objects.update_or_create(
            sku=v["sku"],
            defaults={
                "product": product,
                "variant": v["variant"],
                "price": v["price"],
                "sale_price": v["sale_price"],
                "image_urls": v["image_urls"],
                "is_buyable": v["is_buyable"],
            },
        )


def enrich_category(crawler, category: Category) -> dict:
    """Enrich every pending product in one category. Marks pdp_done at the
    end if nothing is left pending."""
    from crawlers.base import ProductNotFound

    pending = list(
        Product.objects.filter(
            store=category.store, product_categories__category=category, pdp_scraped_at__isnull=True,
        ).distinct()
    )
    done = 0
    for product in pending:
        if not product.url:
            product.pdp_scraped_at = timezone.now()
            product.save(update_fields=["pdp_scraped_at"])
            continue
        try:
            result = crawler.fetch_product_detail(product.url)
        except ProductNotFound:
            product.pdp_scraped_at = timezone.now()
            product.save(update_fields=["pdp_scraped_at"])
            continue

        if result is None:
            product.pdp_scraped_at = timezone.now()
            product.save(update_fields=["pdp_scraped_at"])
            continue

        persist_pdp(product, result)
        done += 1

    still_pending = Product.objects.filter(
        store=category.store, product_categories__category=category, pdp_scraped_at__isnull=True,
    ).exists()
    if not still_pending:
        Category.objects.filter(pk=category.pk).update(pdp_done=True)

    return {"enriched": done, "pending_before": len(pending)}


# --------------------------------------------------------------------------- #
# "Launch full crawl" admin action
# --------------------------------------------------------------------------- #
def launch_full_crawl_chain(store: Store):
    """Chain discover -> listing(full) -> pdp(full) as three CrawlJobs.

    Each phase task only returns once its own phase has fully finished (see
    jobs/tasks.py), so chaining them guarantees the right order even though
    Celery itself doesn't know about the phase dependency.
    """
    from celery import chain

    from .models import CrawlJob
    from .tasks import run_discover_job, run_listing_job, run_pdp_job

    discover_job = CrawlJob.objects.create(
        store=store, phase=CrawlJob.PHASE_DISCOVER, triggered_by=CrawlJob.TRIGGER_MANUAL,
    )
    listing_job = CrawlJob.objects.create(
        store=store, phase=CrawlJob.PHASE_LISTING, scope=CrawlJob.SCOPE_FULL,
        triggered_by=CrawlJob.TRIGGER_MANUAL,
    )
    pdp_job = CrawlJob.objects.create(
        store=store, phase=CrawlJob.PHASE_PDP, scope=CrawlJob.SCOPE_FULL,
        triggered_by=CrawlJob.TRIGGER_MANUAL,
    )
    chain(
        run_discover_job.si(discover_job.pk),
        run_listing_job.si(listing_job.pk),
        run_pdp_job.si(pdp_job.pk),
    ).delay()
    return [discover_job, listing_job, pdp_job]
