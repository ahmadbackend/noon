"""SQLAlchemy models for the noon category catalog.

One row per category. The authoritative key is ``code`` (the slug/path used
in the catalog API URL); ``id_category`` is noon's stable numeric id and is
present for every category that appears in a ``facets.category`` tree (alias
seed categories such as ``eg-kids-clothing`` have no numeric id).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# Lifecycle of a category row:
#   pending  -> discovered (from a facet tree or seed) but its own catalog
#               endpoint has not been called yet, so totals are unknown.
#   fetched  -> its own endpoint was called; total_products/total_pages set.
#   error    -> its endpoint failed repeatedly (see `error` column).
STATUS_PENDING = "pending"
STATUS_FETCHED = "fetched"
STATUS_ERROR = "error"


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # noon's stable identifiers (from facets.category tree nodes).
    id_category: Mapped[int | None] = mapped_column(
        BigInteger, unique=True, index=True, nullable=True
    )
    id_category_parent: Mapped[int | None] = mapped_column(
        BigInteger, index=True, nullable=True
    )

    # The slug / path used by the catalog API, e.g.
    #   "home-and-kitchen/home-appliances-31235/small-appliances/fryers"
    #   "eg-kids-clothing"
    code: Mapped[str] = mapped_column(String(512), unique=True, index=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(512), nullable=True)  # Arabic

    # URLs
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)          # website
    api_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)      # catalog API
    canonical_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Tree position
    depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_leaf: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Totals (from the category's OWN catalog response: nbHits / nbPages).
    # NOTE: noon caps nbPages at 10 regardless of nbHits.
    total_products: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Product-scraping progress (filled by the later product phase).
    last_scraped_page: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_scraped_product: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # PDP enrichment phase: True once every product in this category has been
    # PDP-enriched. Per-product resume is via products.pdp_scraped_at.
    pdp_done: Mapped[bool] = mapped_column(
        Boolean, default=False, index=True, nullable=False
    )

    # Bookkeeping
    status: Mapped[str] = mapped_column(
        String(16), default=STATUS_PENDING, index=True, nullable=False
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return (
            f"<Category {self.code!r} id_category={self.id_category} "
            f"status={self.status} products={self.total_products}>"
        )


class Product(Base):
    """One row per noon ``sku_config`` (the parent/listing product).

    description / dimensions / child variants come from the Product Detail
    Page API and are populated by a later PDP enrichment pass - they stay
    NULL for now. Everything else is filled from the catalog listing.
    """

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sku_config: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    sku: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    catalog_sku: Mapped[str | None] = mapped_column(String(64), nullable=True)

    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    brand: Mapped[str | None] = mapped_column(String(256), nullable=True)
    brand_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    store_name: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # From the listing: plp_specifications (capacity, wattage, colour, ...).
    specifications: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    image_urls: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    primary_image_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    rating_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    rating_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating_best: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # PDP enrichment (from the product page RSC payload):
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    dimensions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Full PDP specifications list [{code,name,value,value_code}, ...].
    pdp_specifications: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Colour/option group -> sibling sku_config products (each its own PDP).
    variant_group: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    pdp_scraped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    categories: Mapped[list["ProductCategory"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    history: Mapped[list["ProductHistory"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    children: Mapped[list["ChildProduct"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Product {self.sku_config!r} {self.name!r:.30}>"


class ProductCategory(Base):
    """Many-to-many: a product can be listed in several categories."""

    __tablename__ = "product_categories"
    __table_args__ = (
        UniqueConstraint("product_id", "category_id", name="uq_product_category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    category_id: Mapped[int] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), index=True, nullable=False
    )
    is_ad: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="categories")


class ProductHistory(Base):
    """Price / promo snapshot. A new row is written only when something
    changed versus the latest snapshot (see scrape_products.py)."""

    __tablename__ = "product_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_buyable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    offer_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Bundled promo signals: discount_tag_title/detail/terms/code, deal_tag,
    # product_badges, nudges, low_stock_nudge_value.
    promo: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    scraped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    product: Mapped["Product"] = relationship(back_populates="history")


class ChildProduct(Base):
    """A variant under a sku_config (size/colour/...). PDP-only - the table
    exists now and is populated by the later PDP pass."""

    __tablename__ = "child_products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    variant: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # {size,colour}
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    image_urls: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    is_buyable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    product: Mapped["Product"] = relationship(back_populates="children")
