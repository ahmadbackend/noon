"""Registry of installed crawler plugins.

Each plugin app registers itself from its AppConfig.ready(), e.g.:

    # crawlers/noon/apps.py
    class NoonCrawlerConfig(AppConfig):
        def ready(self):
            from crawlers.registry import register_crawler
            from .crawler import NoonCrawler
            register_crawler(NoonCrawler)

`jobs/tasks.py` resolves a `Store.crawler_slug` through `get_crawler()` and
never imports a concrete crawler module directly, so adding a new site never
touches `jobs/`.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import BaseCrawler

_REGISTRY: dict[str, type["BaseCrawler"]] = {}


def register_crawler(crawler_cls: type["BaseCrawler"]) -> None:
    slug = crawler_cls.slug
    if slug in _REGISTRY and _REGISTRY[slug] is not crawler_cls:
        raise ValueError(f"crawler slug {slug!r} already registered to {_REGISTRY[slug]!r}")
    _REGISTRY[slug] = crawler_cls


def get_crawler_class(slug: str) -> type["BaseCrawler"]:
    try:
        return _REGISTRY[slug]
    except KeyError as exc:
        raise LookupError(
            f"no crawler registered for slug {slug!r}; installed: {sorted(_REGISTRY)}"
        ) from exc


def get_crawler(store) -> "BaseCrawler":
    """Instantiate the crawler for a catalog.Store."""
    cls = get_crawler_class(store.crawler_slug)
    return cls(store_slug=store.slug)


def available_slugs() -> list[str]:
    return sorted(_REGISTRY)
