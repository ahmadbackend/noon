"""Celery tasks. One task = one full category (pages 1..N, resumable)."""
from __future__ import annotations

import logging
import os

from celery_app import app
from db import get_session
from models import STATUS_FETCHED, Category
from noon_client import CatalogClient
from scrape_products import MAX_PRODUCTS, scrape_category_pages
from shared_state import CookieStore, RateLimiter

log = logging.getLogger("noon.tasks")

# One client per worker PROCESS (solo pool => one task at a time), reusing the
# curl_cffi session and the SHARED Redis cookie store + global rate limiter.
_CLIENT: CatalogClient | None = None


def _client() -> CatalogClient:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = CatalogClient(
            cookie_store=CookieStore(), rate_limiter=RateLimiter())
    return _CLIENT


@app.task(name="noon.ping", max_retries=0)
def ping() -> dict:
    """Health check: proves broker + worker round-trip without any network."""
    return {"pong": True, "pid": os.getpid()}


@app.task(name="noon.scrape_category", bind=True, max_retries=0)
def scrape_category(self, category_id: int) -> dict:
    """Scrape one category. Any error propagates -> task_failure -> kill-all."""
    with get_session() as s:
        cat = s.get(Category, category_id)
        if cat is None:
            return {"category_id": category_id, "skipped": "not found"}
        code = cat.code
        total_pages = cat.total_pages or 1
        done_page = cat.last_scraped_page
        eligible = (
            cat.status == STATUS_FETCHED
            and cat.total_products
            and 0 < cat.total_products <= MAX_PRODUCTS
        )
    if not eligible:
        return {"category_id": category_id, "code": code,
                "skipped": "not eligible (>%d products or not fetched)"
                           % MAX_PRODUCTS}

    log.info("scrape_category id=%s code=%s pages>%s",
             category_id, code, done_page)
    return scrape_category_pages(
        _client(), category_id, code, total_pages, done_page)


@app.task(name="noon.enrich_category", bind=True, max_retries=0)
def enrich_category(self, category_id: int) -> dict:
    """PDP-enrich every product in one category. Resumable; any genuine
    failure propagates -> task_failure -> supervisor kill-all."""
    from enrich_products import enrich_category as _enrich

    with get_session() as s:
        cat = s.get(Category, category_id)
        if cat is None:
            return {"category_id": category_id, "skipped": "not found"}
        code = cat.code
        if cat.pdp_done:
            return {"category_id": category_id, "code": code,
                    "skipped": "already pdp_done"}
    return _enrich(_client(), category_id, code)
