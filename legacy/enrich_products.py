"""PDP enrichment: one category per worker.

For each product linked to the category (skipping ones already enriched via
``products.pdp_scraped_at``), GET its product page, parse the SSR RSC
payload, fill description/dimensions/specifications/variant_group on
``products`` and upsert size variants into ``child_products``. When every
product in the category is enriched, set ``categories.pdp_done = True``.

Resumable: a crash leaves pdp_done False; the next run skips already-enriched
products (so a product shared by N categories is fetched once).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from db import get_session
from models import STATUS_FETCHED, Category, ChildProduct, Product, ProductCategory
from noon_client import CatalogClient
from pdp_parse import parse_pdp
from scrape_products import _run_txn_with_retry

log = logging.getLogger("noon.pdp")


def eligible_pdp_categories(limit: int | None = None) -> list[tuple[int, str]]:
    """(category_id, code) for categories needing PDP enrichment.

    Eligible = listing-scraped (status fetched, has products) and not yet
    pdp_done.
    """
    with get_session() as s:
        q = (
            select(Category.id, Category.code)
            .where(
                Category.status == STATUS_FETCHED,
                Category.pdp_done.is_(False),
                Category.id.in_(select(ProductCategory.category_id).distinct()),
            )
            .order_by(Category.total_products.asc())
        )
        if limit:
            q = q.limit(limit)
        return [(r[0], r[1]) for r in s.execute(q).all()]


def _pending_products(category_id: int) -> list[tuple[int, str]]:
    """(product_id, url) for products in the category not yet PDP-enriched."""
    with get_session() as s:
        q = (
            select(Product.id, Product.url)
            .join(ProductCategory, ProductCategory.product_id == Product.id)
            .where(
                ProductCategory.category_id == category_id,
                Product.pdp_scraped_at.is_(None),
            )
        )
        return [(r[0], r[1]) for r in s.execute(q).all()]


def _persist(product_id: int, parsed: dict) -> None:
    """Update the product + upsert its size variants (deadlock-retried)."""
    prod = parsed["product"]
    variants = parsed["variants"]

    def _work() -> None:
        with get_session() as s:
            p = s.get(Product, product_id)
            if p is None:
                return
            p.description = prod.get("description") or p.description
            p.dimensions = prod.get("dimensions")
            p.pdp_specifications = prod.get("pdp_specifications")
            p.variant_group = prod.get("variant_group")
            if prod.get("image_urls"):
                p.image_urls = prod["image_urls"]
            p.pdp_scraped_at = datetime.now(timezone.utc)

            for v in variants:
                if not v.get("sku"):
                    continue
                stmt = pg_insert(ChildProduct).values(
                    product_id=product_id,
                    sku=v["sku"],
                    variant=v["variant"],
                    price=v["price"],
                    sale_price=v["sale_price"],
                    image_urls=v["image_urls"],
                    is_buyable=v["is_buyable"],
                ).on_conflict_do_update(
                    index_elements=[ChildProduct.sku],
                    set_={
                        "product_id": product_id,
                        "variant": v["variant"],
                        "price": v["price"],
                        "sale_price": v["sale_price"],
                        "image_urls": v["image_urls"],
                        "is_buyable": v["is_buyable"],
                        "updated_at": func.now(),
                    },
                )
                s.execute(stmt)
            s.commit()

    _run_txn_with_retry(_work)


def _mark_scraped(product_id: int) -> None:
    """Mark a product attempted (no PDP data) so a category can complete."""
    def _work() -> None:
        with get_session() as s:
            p = s.get(Product, product_id)
            if p is not None:
                p.pdp_scraped_at = datetime.now(timezone.utc)
                s.commit()
    _run_txn_with_retry(_work)


def enrich_category(client: CatalogClient, category_id: int, code: str) -> dict:
    """Enrich every pending product in one category. Marks pdp_done at end.

    Transient fetch failures propagate (kill-switch). 404 / unparseable
    pages just mark the product attempted so the category can finish.
    """
    pending = _pending_products(category_id)
    log.info("PDP enrich cat=%s code=%s: %d pending products",
             category_id, code, len(pending))
    done = 0
    for product_id, url in pending:
        if not url:
            _mark_scraped(product_id)
            continue
        try:
            html = client.get_html(url)
        except RuntimeError as exc:
            if "404" in str(exc):
                log.warning("404 PDP product_id=%s url=%s - skipping",
                            product_id, url)
                _mark_scraped(product_id)
                continue
            raise  # genuine failure -> task_failure -> supervisor kill-all

        parsed = parse_pdp(html)
        if not parsed:
            log.warning("no product object in PDP product_id=%s url=%s",
                        product_id, url)
            _mark_scraped(product_id)
            continue
        _persist(product_id, parsed)
        done += 1

    # Category complete only if nothing is still pending.
    if not _pending_products(category_id):
        def _finish() -> None:
            with get_session() as s:
                c = s.get(Category, category_id)
                if c is not None:
                    c.pdp_done = True
                    s.commit()
        _run_txn_with_retry(_finish)
        log.info("category %s PDP-complete", code)

    return {"category_id": category_id, "code": code,
            "enriched": done, "pending_before": len(pending)}
