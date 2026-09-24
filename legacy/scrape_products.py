"""Scrape product info from the catalog listing into PostgreSQL.

Only categories with 0 < total_products <= MAX_PRODUCTS (default 500) are
scraped, because noon caps the catalog API at 10 pages (~500 products): a
category over that limit cannot be fully covered from the listing, so we skip
it (it will be reachable through its smaller leaf children instead).

Per scraped page we:
  * upsert each hit into `products` (listing fields; description/dimensions/
    variants stay NULL for the later PDP pass),
  * link product<->category in `product_categories` (many-to-many),
  * append a `product_history` row only when price/sale/promo/buyable changed,
  * advance the category's last_scraped_page / last_scraped_product so the
    run is fully resumable.

Usage:
  python scrape_products.py init        # create the product tables
  python scrape_products.py scrape [--limit N] [--max-requests N] [--rescrape]
  python scrape_products.py stats
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import OperationalError

import config
from db import engine, get_session, init_db
from models import (  # noqa: F401 - importing registers ALL tables on Base
    STATUS_FETCHED,
    Category,
    Product,
    ProductCategory,
    ProductHistory,
)
from noon_client import CatalogClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("noon.products")

MAX_PRODUCTS = int(os.environ.get("NOON_MAX_PRODUCTS", "500"))

# Listing fields we treat as "promotion" signals.
_PROMO_KEYS = (
    "discount_tag_title",
    "discount_tag_detail",
    "discount_tag_terms",
    "discount_tag_code",
    "discount_code_display_text",
    "discount_canonical_url",
    "deal_tag",
    "product_badges",
    "nudges",
    "low_stock_nudge_value",
)


# --------------------------------------------------------------------------- #
# Parsing (pure - unit-testable offline)
# --------------------------------------------------------------------------- #
def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_hit(hit: dict[str, Any]) -> dict[str, Any] | None:
    """Split one catalog hit into product fields + a price/promo snapshot."""
    sku_config = hit.get("sku_config") or hit.get("sku")
    if not sku_config:
        return None

    rating = hit.get("product_rating") or {}
    slug = hit.get("url")
    # noon PDP URL pattern: /<locale>/<slug>/<sku_config>/p/
    full_url = (
        f"{config.SITE_ROOT}/{config.LOCALE_PREFIX}/{slug}/{sku_config}/p/"
        if slug and not slug.startswith("http")
        else slug
    )
    price = _num(hit.get("price"))
    sale = _num(hit.get("sale_price"))
    disc = None
    if price and sale and price > 0 and sale < price:
        disc = round((price - sale) / price * 100, 2)

    promo = {k: hit[k] for k in _PROMO_KEYS if hit.get(k) not in (None, [], "", {})}

    product = {
        "sku_config": sku_config,
        "sku": hit.get("sku"),
        "catalog_sku": hit.get("catalog_sku"),
        "name": hit.get("name"),
        "brand": hit.get("brand"),
        "brand_code": hit.get("brand_code"),
        "url": full_url,
        "store_name": hit.get("store_name"),
        "specifications": hit.get("plp_specifications") or None,
        "image_urls": hit.get("image_urls") or None,
        "primary_image_url": hit.get("image_url"),
        "rating_value": _num(rating.get("value")),
        "rating_count": rating.get("count"),
        "rating_best": rating.get("best_rating"),
    }
    snapshot = {
        "price": price,
        "sale_price": sale,
        "discount_pct": disc,
        "is_buyable": hit.get("is_buyable"),
        "offer_code": hit.get("offer_code"),
        "promo": promo or None,
    }
    return {"product": product, "snapshot": snapshot, "is_ad": hit.get("is_ad")}


# Postgres SQLSTATEs that mean "transient, just retry the transaction":
#   40P01 = deadlock_detected, 40001 = serialization_failure
_RETRY_SQLSTATES = {"40P01", "40001"}
_TXN_RETRIES = 6


def _is_transient(exc: OperationalError) -> bool:
    return getattr(getattr(exc, "orig", None), "sqlstate", None) in _RETRY_SQLSTATES


def _run_txn_with_retry(work):
    """Run a DB unit-of-work, retrying on deadlock/serialization.

    A deadlock under concurrent upserts is EXPECTED (Postgres aborts one
    txn so it can retry) - it must not trip the supervisor's kill-all.
    `work` must open its own session so each attempt is a fresh txn.
    """
    for attempt in range(1, _TXN_RETRIES + 1):
        try:
            return work()
        except OperationalError as exc:
            if not _is_transient(exc) or attempt == _TXN_RETRIES:
                raise
            backoff = min(0.1 * 2 ** attempt, 4.0) + random.uniform(0, 0.4)
            log.warning("DB contention (%s) attempt %d/%d - retry in %.2fs",
                        getattr(exc.orig, "sqlstate", "?"),
                        attempt, _TXN_RETRIES, backoff)
            time.sleep(backoff)


def _snapshot_sig(s: dict[str, Any]) -> str:
    return json.dumps(
        [s.get("price"), s.get("sale_price"), s.get("is_buyable"),
         s.get("offer_code"), s.get("promo")],
        sort_keys=True, ensure_ascii=False, default=str,
    )


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #
def _upsert_product(session, prod: dict[str, Any]) -> int:
    stmt = pg_insert(Product).values(**prod)
    update = {k: getattr(stmt.excluded, k) for k in prod if k != "sku_config"}
    update["last_seen_at"] = func.now()
    stmt = stmt.on_conflict_do_update(
        index_elements=[Product.sku_config], set_=update
    ).returning(Product.id)
    return session.execute(stmt).scalar_one()


def _link_category(session, product_id: int, category_id: int, is_ad) -> None:
    stmt = pg_insert(ProductCategory).values(
        product_id=product_id, category_id=category_id, is_ad=is_ad
    ).on_conflict_do_update(
        constraint="uq_product_category",
        set_={"last_seen_at": func.now(), "is_ad": is_ad},
    )
    session.execute(stmt)


def _maybe_history(session, product_id: int, snap: dict[str, Any]) -> bool:
    last = session.execute(
        select(ProductHistory)
        .where(ProductHistory.product_id == product_id)
        .order_by(ProductHistory.scraped_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if last is not None:
        prev = {
            "price": last.price, "sale_price": last.sale_price,
            "is_buyable": last.is_buyable, "offer_code": last.offer_code,
            "promo": last.promo,
        }
        if _snapshot_sig(prev) == _snapshot_sig(snap):
            return False
    session.add(ProductHistory(product_id=product_id, **snap))
    return True


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_init() -> None:
    init_db()
    log.info("product tables ready on %s",
             engine.url.render_as_string(hide_password=True))


def _eligible(session, limit: int | None, rescrape: bool):
    q = (
        select(Category)
        .where(
            Category.status == STATUS_FETCHED,
            Category.total_products.is_not(None),
            Category.total_products > 0,
            Category.total_products <= MAX_PRODUCTS,
        )
        .order_by(Category.total_products.desc())
    )
    if not rescrape:
        # Skip categories already fully paged.
        q = q.where(
            (Category.last_scraped_page == 0)
            | (Category.last_scraped_page < func.coalesce(Category.total_pages, 1))
        )
    if limit:
        q = q.limit(limit)
    return session.execute(q).scalars().all()


def eligible_category_ids(rescrape: bool = False,
                          limit: int | None = None) -> list[tuple]:
    """(cat_id, code, total_pages, done_page) for every category to scrape."""
    with get_session() as s:
        cats = _eligible(s, limit, rescrape)
        return [(c.id, c.code, c.total_pages or 1,
                 0 if rescrape else c.last_scraped_page) for c in cats]


def _scrape_page(client: CatalogClient, cat_id: int, code: str,
                 page: int, pages: int) -> int:
    """Fetch + persist one catalog page. Returns hit count.

    Raises on fetch failure so callers (and Celery) can fail fast.
    """
    data = client.get_catalog(code, page)
    hits = data.get("hits") or []
    # Parse once; sort by sku_config so EVERY worker takes the products
    # unique-index locks in the same global order -> no lock-ordering
    # deadlock cycle between workers sharing products across categories.
    parsed = [p for p in (parse_hit(h) for h in hits) if p]
    parsed.sort(key=lambda p: p["product"]["sku_config"])

    def _work() -> int:
        n_hist = 0
        last_sku = None
        with get_session() as s:
            for item in parsed:
                pid = _upsert_product(s, item["product"])
                _link_category(s, pid, cat_id, item["is_ad"])
                if _maybe_history(s, pid, item["snapshot"]):
                    n_hist += 1
                last_sku = item["product"]["sku_config"]
            cat = s.get(Category, cat_id)
            cat.last_scraped_page = page
            if last_sku:
                cat.last_scraped_product = last_sku
            s.commit()
        return n_hist

    n_hist = _run_txn_with_retry(_work)
    log.info("[%s] page %d/%d: %d hits, %d history rows",
             code, page, pages, len(hits), n_hist)
    return len(hits)


def scrape_category_pages(client: CatalogClient, cat_id: int, code: str,
                          total_pages: int, done_page: int) -> dict:
    """Scrape every remaining page of one category. Reusable by CLI + Celery.

    Resumable: starts at done_page+1. Any fetch error propagates to the
    caller (the production supervisor turns that into a kill-all).
    """
    pages = min(total_pages, 10)
    start = done_page + 1 if done_page < pages else pages + 1
    total_hits = 0
    for page in range(start, pages + 1):
        total_hits += _scrape_page(client, cat_id, code, page, pages)
    return {"category_id": cat_id, "code": code,
            "pages_scraped": max(0, pages - start + 1), "hits": total_hits}


def cmd_scrape(limit: int | None, max_requests: int | None, rescrape: bool) -> None:
    init_db()
    cat_ids = eligible_category_ids(rescrape, limit)
    log.info("%d eligible categories (<= %d products)", len(cat_ids), MAX_PRODUCTS)
    client = CatalogClient()
    reqs = 0
    try:
        for cat_id, code, total_pages, done_page in cat_ids:
            pages = min(total_pages, 10)
            start = done_page + 1 if done_page < pages else pages + 1
            for page in range(start, pages + 1):
                if max_requests and reqs >= max_requests:
                    log.info("hit --max-requests=%d, stopping", max_requests)
                    return
                reqs += 1
                try:
                    _scrape_page(client, cat_id, code, page, pages)
                except Exception as exc:  # noqa: BLE001 - CLI is lenient
                    log.error("[%s p%d] fetch failed: %s", code, page, exc)
                    break  # move to next category; resume later
    finally:
        client.close()
    cmd_stats()


def cmd_stats() -> None:
    with get_session() as s:
        prods = s.scalar(select(func.count()).select_from(Product)) or 0
        hist = s.scalar(select(func.count()).select_from(ProductHistory)) or 0
        links = s.scalar(select(func.count()).select_from(ProductCategory)) or 0
        eligible = s.scalar(
            select(func.count()).select_from(Category).where(
                Category.status == STATUS_FETCHED,
                Category.total_products > 0,
                Category.total_products <= MAX_PRODUCTS,
            )
        ) or 0
        done = s.scalar(
            select(func.count()).select_from(Category).where(
                Category.status == STATUS_FETCHED,
                Category.total_products > 0,
                Category.total_products <= MAX_PRODUCTS,
                Category.last_scraped_page >= func.coalesce(Category.total_pages, 1),
            )
        ) or 0
    log.info("products=%d  history=%d  product_categories=%d  "
             "categories_eligible=%d (scraped=%d)",
             prods, hist, links, eligible, done)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="noon.com Egypt product scraper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("stats")
    sc = sub.add_parser("scrape")
    sc.add_argument("--limit", type=int, default=None,
                    help="max categories to process this run")
    sc.add_argument("--max-requests", type=int, default=None,
                    help="stop after N catalog page requests")
    sc.add_argument("--rescrape", action="store_true",
                    help="ignore saved progress and re-page from page 1")
    args = p.parse_args(argv)

    match args.cmd:
        case "init":
            cmd_init()
        case "scrape":
            cmd_scrape(args.limit, args.max_requests, args.rescrape)
        case "stats":
            cmd_stats()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
