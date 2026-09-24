from __future__ import annotations

from crawlers.base import (
    BaseCrawler,
    CategoryDiscoveryResult,
    CategoryPageResult,
    DiscoveredCategory,
    PdpResult,
    ProductHit,
    ProductNotFound,
)

from . import config, parser
from .client import CatalogClient, site_url


class NoonCrawler(BaseCrawler):
    slug = "noon"

    def __init__(self, store_slug: str) -> None:
        super().__init__(store_slug)
        self._client: CatalogClient | None = None

    def _get_client(self) -> CatalogClient:
        if self._client is None:
            self._client = CatalogClient()
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # ------------------------------------------------------------------ #
    def seed_categories(self):
        for code in config.SEED_CODES:
            code = code.strip("/")
            yield DiscoveredCategory(code=code, url=site_url(code))

    def discover_category(self, code: str) -> CategoryDiscoveryResult:
        data = self._get_client().get_catalog(code)
        nodes_raw = parser.extract_category_facet(data)

        def _str_or_none(v):
            return str(v) if v is not None else None

        by_code: dict[str, DiscoveredCategory] = {}
        for row in parser.flatten_tree(nodes_raw):
            by_code[row["code"]] = DiscoveredCategory(
                code=row["code"],
                name=row["name"],
                external_id=_str_or_none(row["external_id"]),
                external_parent_id=_str_or_none(row["external_parent_id"]),
                url=row["url"],
                api_url=row["api_url"],
                depth=row["depth"],
                is_leaf=row["is_leaf"],
            )

        return CategoryDiscoveryResult(
            total_products=data.get("nbHits"),
            total_pages=data.get("nbPages"),
            canonical_url=data.get("canonical_url"),
            tree_nodes=list(by_code.values()),
        )

    # ------------------------------------------------------------------ #
    def fetch_category_page(self, category_code: str, page: int) -> CategoryPageResult:
        data = self._get_client().get_catalog(category_code, page)
        hits: list[ProductHit] = []
        for hit in data.get("hits") or []:
            parsed = parser.parse_hit(hit)
            if not parsed:
                continue
            hits.append(ProductHit(
                sku_config=parsed["product"]["sku_config"],
                fields=parsed["product"],
                snapshot=parsed["snapshot"],
                is_ad=parsed["is_ad"],
            ))
        return CategoryPageResult(
            total_products=data.get("nbHits"),
            total_pages=data.get("nbPages"),
            hits=hits,
        )

    # ------------------------------------------------------------------ #
    def fetch_product_detail(self, url: str) -> PdpResult | None:
        try:
            html = self._get_client().get_html(url)
        except RuntimeError as exc:
            if "404" in str(exc):
                raise ProductNotFound(str(exc)) from exc
            raise

        parsed = parser.parse_pdp(html)
        if not parsed:
            return None
        return PdpResult(fields=parsed["product"], variants=parsed["variants"])
