"""The plug-and-play crawler contract.

A new site is added by creating a `crawlers/<slug>/` Django app whose
AppConfig registers a `BaseCrawler` subclass in `crawlers.registry` (see
`crawlers/noon/apps.py` for the reference implementation). Nothing outside
that package needs to change — `jobs/tasks.py` only ever talks to a store
through this interface.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass
class DiscoveredCategory:
    """One category node yielded by `BaseCrawler.discover_categories()`."""

    code: str
    name: str | None = None
    external_id: str | None = None
    external_parent_id: str | None = None
    url: str | None = None
    api_url: str | None = None
    canonical_url: str | None = None
    depth: int | None = None
    is_leaf: bool | None = None


@dataclass
class CategoryDiscoveryResult:
    """What `BaseCrawler.discover_category()` hands back for one category's
    own catalog endpoint: its totals plus every node found in its facet
    tree (siblings/children across the whole department it belongs to)."""

    total_products: int | None
    total_pages: int | None
    canonical_url: str | None
    tree_nodes: list[DiscoveredCategory]


@dataclass
class CategoryPageResult:
    """What `BaseCrawler.fetch_category_page()` hands back for one page."""

    total_products: int | None
    total_pages: int | None
    hits: list["ProductHit"]


@dataclass
class ProductHit:
    """One product as seen in a category listing page."""

    sku_config: str
    fields: dict[str, Any]      # maps onto catalog.Product's own columns
    snapshot: dict[str, Any]    # maps onto catalog.PriceSnapshot's own columns
    is_ad: bool | None = None


@dataclass
class PdpResult:
    """Parsed product-detail-page data for one product."""

    fields: dict[str, Any]           # description/dimensions/pdp_specifications/...
    variants: list[dict[str, Any]] = field(default_factory=list)  # -> ChildProduct rows


class BaseCrawler(ABC):
    """Implement this once per site. One instance is created per crawl task
    (workers are stateless between tasks; any session/cookie caching a
    crawler needs should go through Redis, keyed by `self.store_slug`, the
    way `crawlers/noon` does it)."""

    #: Must match `Store.crawler_slug` for any Store using this plugin.
    slug: str

    def __init__(self, store_slug: str) -> None:
        self.store_slug = store_slug

    @abstractmethod
    def seed_categories(self) -> Iterable[DiscoveredCategory]:
        """Bootstrap entry points for category discovery (pending placeholders)."""

    @abstractmethod
    def discover_category(self, code: str) -> CategoryDiscoveryResult:
        """Fetch one category's own catalog endpoint: its totals plus every
        node in its facet tree. Raises on a genuine fetch failure."""

    @abstractmethod
    def fetch_category_page(self, category_code: str, page: int) -> CategoryPageResult:
        """Fetch one page of a category's product listing."""

    @abstractmethod
    def fetch_product_detail(self, url: str) -> PdpResult | None:
        """Fetch + parse a product detail page. None if the page has no
        usable product data (e.g. delisted)."""

    def close(self) -> None:
        """Release any held resources (HTTP session, etc). Optional override."""


class ProductNotFound(Exception):
    """Raised by `fetch_product_detail()` for a definitively-gone page
    (e.g. HTTP 404) so callers can mark the product attempted instead of
    treating it as a transient/blocking failure."""
