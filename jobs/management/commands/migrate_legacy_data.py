"""One-off: copy the legacy SQLAlchemy-managed noon data into the new Django
schema.

The legacy pipeline (root-level config.py/db.py/models.py, now archived
under legacy/) already collected real data into a separate Postgres
database (LEGACY_DATABASE_URL, default `noon`). This command reads it with a
raw psycopg connection — it does NOT import the legacy Python modules — and
bulk-inserts equivalent rows into catalog.{Category,Product,ProductCategory,
PriceSnapshot,ChildProduct} for a `noon` Store.

Usage:
  python manage.py migrate_legacy_data [--batch-size 5000]

Safe to re-run: if the `noon` Store already has categories/products, the
command aborts unless --force is passed (it does not attempt to merge).
"""
from __future__ import annotations

import logging

import psycopg
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from psycopg.rows import dict_row

from catalog.models import Category, ChildProduct, PriceSnapshot, Product, ProductCategory, Store

log = logging.getLogger("jobs.migrate_legacy_data")


class Command(BaseCommand):
    help = "Copy data from the legacy SQLAlchemy noon database into the new Django schema."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=5000)
        parser.add_argument("--force", action="store_true",
                             help="proceed even if the noon Store already has data")

    def handle(self, *args, **options):
        batch_size: int = options["batch_size"]
        store, _ = Store.objects.get_or_create(
            slug="noon", defaults={"name": "noon.com Egypt", "base_url": "https://www.noon.com",
                                    "crawler_slug": "noon"},
        )
        if Category.objects.filter(store=store).exists() and not options["force"]:
            raise CommandError(
                "the 'noon' Store already has categories — pass --force to migrate anyway "
                "(rows are not de-duplicated against what's already there)."
            )

        with psycopg.connect(settings.LEGACY_DATABASE_URL, row_factory=dict_row) as conn:
            category_map = self._migrate_categories(conn, store, batch_size)
            product_map = self._migrate_products(conn, store, batch_size)
            self._migrate_product_categories(conn, product_map, category_map, batch_size)
            self._migrate_price_history(conn, product_map, batch_size)
            self._migrate_child_products(conn, product_map, batch_size)

        self.stdout.write(self.style.SUCCESS(
            f"migrated {len(category_map)} categories, {len(product_map)} products"
        ))

    # ------------------------------------------------------------------ #
    def _migrate_categories(self, conn, store: Store, batch_size: int) -> dict[int, int]:
        legacy_to_new: dict[int, int] = {}
        with conn.cursor(name="legacy_categories") as cur:
            cur.execute("""
                SELECT id, id_category, id_category_parent, code, name, url, api_url,
                       canonical_url, depth, is_leaf, total_products, total_pages,
                       last_scraped_page, last_scraped_product, pdp_done, status, error
                FROM categories ORDER BY id
            """)
            batch: list[Category] = []
            legacy_ids: list[int] = []
            for row in cur:
                batch.append(Category(
                    store=store,
                    external_id=str(row["id_category"]) if row["id_category"] is not None else None,
                    external_parent_id=str(row["id_category_parent"]) if row["id_category_parent"] is not None else None,
                    code=row["code"], name=row["name"], url=row["url"], api_url=row["api_url"],
                    canonical_url=row["canonical_url"], depth=row["depth"], is_leaf=row["is_leaf"],
                    total_products=row["total_products"], total_pages=row["total_pages"],
                    last_scraped_page=row["last_scraped_page"] or 0,
                    last_scraped_product=row["last_scraped_product"],
                    pdp_done=row["pdp_done"] or False, status=row["status"] or "pending",
                    error=row["error"],
                ))
                legacy_ids.append(row["id"])
                if len(batch) >= batch_size:
                    self._flush_categories(batch, legacy_ids, legacy_to_new)
            self._flush_categories(batch, legacy_ids, legacy_to_new)
        log.info("categories migrated: %d", len(legacy_to_new))
        return legacy_to_new

    @staticmethod
    def _flush_categories(batch, legacy_ids, legacy_to_new):
        if not batch:
            return
        created = Category.objects.bulk_create(batch)
        for legacy_id, obj in zip(legacy_ids, created):
            legacy_to_new[legacy_id] = obj.pk
        batch.clear()
        legacy_ids.clear()

    # ------------------------------------------------------------------ #
    def _migrate_products(self, conn, store: Store, batch_size: int) -> dict[int, int]:
        legacy_to_new: dict[int, int] = {}
        with conn.cursor(name="legacy_products") as cur:
            cur.execute("""
                SELECT id, sku_config, sku, catalog_sku, name, brand, brand_code, url,
                       store_name, specifications, image_urls, primary_image_url,
                       rating_value, rating_count, rating_best, description, dimensions,
                       pdp_specifications, variant_group, pdp_scraped_at
                FROM products ORDER BY id
            """)
            batch: list[Product] = []
            legacy_ids: list[int] = []
            for row in cur:
                batch.append(Product(
                    store=store, sku_config=row["sku_config"], sku=row["sku"],
                    catalog_sku=row["catalog_sku"], name=row["name"], brand=row["brand"],
                    brand_code=row["brand_code"], url=row["url"], store_name=row["store_name"],
                    specifications=row["specifications"], image_urls=row["image_urls"],
                    primary_image_url=row["primary_image_url"], rating_value=row["rating_value"],
                    rating_count=row["rating_count"], rating_best=row["rating_best"],
                    description=row["description"], dimensions=row["dimensions"],
                    pdp_specifications=row["pdp_specifications"], variant_group=row["variant_group"],
                    pdp_scraped_at=row["pdp_scraped_at"],
                ))
                legacy_ids.append(row["id"])
                if len(batch) >= batch_size:
                    self._flush_products(batch, legacy_ids, legacy_to_new)
            self._flush_products(batch, legacy_ids, legacy_to_new)
        log.info("products migrated: %d", len(legacy_to_new))
        return legacy_to_new

    @staticmethod
    def _flush_products(batch, legacy_ids, legacy_to_new):
        if not batch:
            return
        created = Product.objects.bulk_create(batch)
        for legacy_id, obj in zip(legacy_ids, created):
            legacy_to_new[legacy_id] = obj.pk
        batch.clear()
        legacy_ids.clear()

    # ------------------------------------------------------------------ #
    def _migrate_product_categories(self, conn, product_map, category_map, batch_size: int) -> None:
        n = 0
        with conn.cursor(name="legacy_product_categories") as cur:
            cur.execute("SELECT product_id, category_id, is_ad FROM product_categories ORDER BY id")
            batch: list[ProductCategory] = []
            for row in cur:
                pid = product_map.get(row["product_id"])
                cid = category_map.get(row["category_id"])
                if pid is None or cid is None:
                    continue
                batch.append(ProductCategory(product_id=pid, category_id=cid, is_ad=row["is_ad"]))
                if len(batch) >= batch_size:
                    ProductCategory.objects.bulk_create(batch, ignore_conflicts=True)
                    n += len(batch)
                    batch.clear()
            if batch:
                ProductCategory.objects.bulk_create(batch, ignore_conflicts=True)
                n += len(batch)
        log.info("product_categories migrated: %d", n)

    # ------------------------------------------------------------------ #
    def _migrate_price_history(self, conn, product_map, batch_size: int) -> None:
        n = 0
        with conn.cursor(name="legacy_product_history") as cur:
            cur.execute("""
                SELECT product_id, price, sale_price, discount_pct, is_buyable, offer_code,
                       promo, scraped_at
                FROM product_history ORDER BY id
            """)
            batch: list[PriceSnapshot] = []
            for row in cur:
                pid = product_map.get(row["product_id"])
                if pid is None:
                    continue
                batch.append(PriceSnapshot(
                    product_id=pid, price=row["price"], sale_price=row["sale_price"],
                    discount_pct=row["discount_pct"], is_buyable=row["is_buyable"],
                    offer_code=row["offer_code"], promo=row["promo"], scraped_at=row["scraped_at"],
                ))
                if len(batch) >= batch_size:
                    PriceSnapshot.objects.bulk_create(batch)
                    n += len(batch)
                    batch.clear()
            if batch:
                PriceSnapshot.objects.bulk_create(batch)
                n += len(batch)
        log.info("price history rows migrated: %d", n)

    # ------------------------------------------------------------------ #
    def _migrate_child_products(self, conn, product_map, batch_size: int) -> None:
        n = 0
        with conn.cursor(name="legacy_child_products") as cur:
            cur.execute("""
                SELECT product_id, sku, variant, price, sale_price, image_urls, is_buyable
                FROM child_products ORDER BY id
            """)
            batch: list[ChildProduct] = []
            for row in cur:
                pid = product_map.get(row["product_id"])
                if pid is None:
                    continue
                batch.append(ChildProduct(
                    product_id=pid, sku=row["sku"], variant=row["variant"], price=row["price"],
                    sale_price=row["sale_price"], image_urls=row["image_urls"],
                    is_buyable=row["is_buyable"],
                ))
                if len(batch) >= batch_size:
                    ChildProduct.objects.bulk_create(batch, ignore_conflicts=True)
                    n += len(batch)
                    batch.clear()
            if batch:
                ChildProduct.objects.bulk_create(batch, ignore_conflicts=True)
                n += len(batch)
        log.info("child products migrated: %d", n)
