"""Generic e-commerce domain models — shared by every crawler plugin.

Nothing here is noon-specific. Site-specific richness lives in the JSONB
catch-all fields (`specifications`, `promo`, `dimensions`,
`pdp_specifications`, `variant_group`), exactly as it did in the original
SQLAlchemy models this was ported from.
"""
from __future__ import annotations

from django.db import models
from django.utils import timezone


class Store(models.Model):
    """One row per plugged-in e-commerce site (noon, bayoumistore, ...)."""

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=128)
    base_url = models.URLField(blank=True)
    # Must match a slug registered in crawlers.registry (crawlers/<slug>/).
    crawler_slug = models.SlugField(
        help_text="Key of the registered crawler plugin that implements this store "
                   "(see crawlers/registry.py).",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


# Lifecycle of a category row:
#   pending  -> discovered but its own catalog endpoint has not been called
#               yet, so totals are unknown.
#   fetched  -> its own endpoint was called; total_products/total_pages set.
#   error    -> its endpoint failed repeatedly (see `error` column).
STATUS_PENDING = "pending"
STATUS_FETCHED = "fetched"
STATUS_ERROR = "error"
CATEGORY_STATUS_CHOICES = [
    (STATUS_PENDING, "Pending"),
    (STATUS_FETCHED, "Fetched"),
    (STATUS_ERROR, "Error"),
]


class Category(models.Model):
    """A node in a store's category tree."""

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="categories")

    # Site's own stable identifiers (e.g. noon's facets.category tree ids).
    external_id = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    external_parent_id = models.CharField(max_length=64, null=True, blank=True, db_index=True)

    # Slug/path used by the site's own catalog API/URL, e.g.
    #   "home-and-kitchen/home-appliances-31235/small-appliances/fryers"
    code = models.CharField(max_length=512)
    name = models.CharField(max_length=512, null=True, blank=True)

    url = models.URLField(max_length=1024, null=True, blank=True)
    api_url = models.CharField(max_length=1024, null=True, blank=True)
    canonical_url = models.URLField(max_length=1024, null=True, blank=True)

    depth = models.IntegerField(null=True, blank=True)
    is_leaf = models.BooleanField(null=True, blank=True)

    # Totals from the category's OWN catalog response.
    total_products = models.IntegerField(null=True, blank=True)
    total_pages = models.IntegerField(null=True, blank=True)

    # Listing-scrape progress (resumable).
    last_scraped_page = models.IntegerField(default=0)
    last_scraped_product = models.CharField(max_length=256, null=True, blank=True)
    # PDP enrichment: True once every product in this category has been
    # PDP-enriched. Per-product resume is via product.pdp_scraped_at.
    pdp_done = models.BooleanField(default=False, db_index=True)

    # Operator control: which categories a scheduled "monitored" crawl covers.
    is_monitored = models.BooleanField(
        default=False, db_index=True,
        help_text="Included in scheduled/'monitored scope' crawl jobs.",
    )

    status = models.CharField(
        max_length=16, choices=CATEGORY_STATUS_CHOICES, default=STATUS_PENDING, db_index=True,
    )
    error = models.TextField(null=True, blank=True)
    discovered_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["store", "code"], name="uq_category_store_code"),
        ]
        indexes = [models.Index(fields=["store", "status"])]
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return f"{self.store.slug}:{self.code}"


class Product(models.Model):
    """One row per site SKU (the parent/listing product)."""

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="products")
    categories = models.ManyToManyField(
        Category, through="ProductCategory", related_name="products",
    )

    sku_config = models.CharField(max_length=64, db_index=True)
    sku = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    catalog_sku = models.CharField(max_length=64, null=True, blank=True)

    name = models.TextField(null=True, blank=True)
    brand = models.CharField(max_length=256, null=True, blank=True)
    brand_code = models.CharField(max_length=128, null=True, blank=True)
    url = models.URLField(max_length=1024, null=True, blank=True)
    store_name = models.CharField(max_length=256, null=True, blank=True)

    # From the listing (plp_specifications: capacity, wattage, colour, ...).
    specifications = models.JSONField(null=True, blank=True)
    image_urls = models.JSONField(null=True, blank=True)
    primary_image_url = models.URLField(max_length=1024, null=True, blank=True)

    rating_value = models.FloatField(null=True, blank=True)
    rating_count = models.IntegerField(null=True, blank=True)
    rating_best = models.IntegerField(null=True, blank=True)

    # PDP enrichment (from the product detail page):
    description = models.TextField(null=True, blank=True)
    dimensions = models.JSONField(null=True, blank=True)
    pdp_specifications = models.JSONField(null=True, blank=True)
    variant_group = models.JSONField(null=True, blank=True)
    pdp_scraped_at = models.DateTimeField(null=True, blank=True)

    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["store", "sku_config"], name="uq_product_store_sku"),
        ]
        indexes = [models.Index(fields=["store", "pdp_scraped_at"])]

    def __str__(self) -> str:
        return f"{self.sku_config} {(self.name or '')[:30]}"

    @property
    def latest_snapshot(self) -> "PriceSnapshot | None":
        return self.history.order_by("-scraped_at").first()


class ProductCategory(models.Model):
    """Many-to-many: a product can be listed in several categories."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="product_categories")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="product_categories")
    is_ad = models.BooleanField(null=True, blank=True)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "category"], name="uq_product_category"),
        ]


class PriceSnapshot(models.Model):
    """Price/promo snapshot. A new row is written only when something
    changed versus the latest snapshot (see jobs/ingest.py)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="history")
    price = models.FloatField(null=True, blank=True)
    sale_price = models.FloatField(null=True, blank=True)
    discount_pct = models.FloatField(null=True, blank=True)
    is_buyable = models.BooleanField(null=True, blank=True)
    offer_code = models.CharField(max_length=64, null=True, blank=True)
    # Bundled promo signals: discount_tag_title/detail/terms/code, deal_tag,
    # product_badges, nudges, low_stock_nudge_value.
    promo = models.JSONField(null=True, blank=True)
    # NOT auto_now_add: the legacy-data migration needs to write historical
    # timestamps (bulk_create/insert would otherwise force "now" on every
    # row). New snapshots created by the crawler just omit this and get the
    # default.
    scraped_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-scraped_at"]

    @property
    def effective_price(self) -> float | None:
        return self.sale_price if self.sale_price is not None else self.price


class ChildProduct(models.Model):
    """A variant under a sku_config (size/colour/...). PDP-only."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="children")
    sku = models.CharField(max_length=64, unique=True, db_index=True)
    variant = models.JSONField(null=True, blank=True)  # {size, colour}
    price = models.FloatField(null=True, blank=True)
    sale_price = models.FloatField(null=True, blank=True)
    image_urls = models.JSONField(null=True, blank=True)
    is_buyable = models.BooleanField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
