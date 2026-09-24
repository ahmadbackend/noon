"""Pure parsing functions for the noon.com plugin — unit-testable offline.

Ported from `scrape_products.py::parse_hit`, `pdp_parse.py`, and
`discover_categories.py`'s facet-tree flattening.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Iterator

from . import config
from .client import api_url, site_url

_DEC = json.JSONDecoder()
_PUSH = re.compile(r'self\.__next_f\.push\(\[1,')
_DIM_RE = re.compile(
    r"dimension|width|height|depth|length|weight|diameter|capacity|"
    r"\bsize\b|volume|measurement",
    re.I,
)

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


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Category facet tree (discovery)
# --------------------------------------------------------------------------- #
def extract_category_facet(data: dict[str, Any]) -> list[dict[str, Any]]:
    for f in data.get("facets") or []:
        if isinstance(f, dict) and f.get("code") == "category":
            return f.get("data") or []
    return []


def flatten_tree(nodes: Iterable[dict[str, Any]], depth: int = 0) -> Iterator[dict[str, Any]]:
    """Yield {external_id, external_parent_id, code, name, depth, is_leaf}."""
    for n in nodes or []:
        children = n.get("children") or []
        code = (n.get("code") or "").strip("/")
        if not code:
            continue
        yield {
            "external_id": n.get("id_category"),
            "external_parent_id": n.get("id_category_parent"),
            "code": code,
            "name": n.get("name"),
            "depth": depth,
            "is_leaf": len(children) == 0,
            "url": site_url(code),
            "api_url": api_url(code),
        }
        yield from flatten_tree(children, depth + 1)


# --------------------------------------------------------------------------- #
# Catalog listing hit -> Product fields + PriceSnapshot fields
# --------------------------------------------------------------------------- #
def parse_hit(hit: dict[str, Any]) -> dict[str, Any] | None:
    """Split one catalog hit into product fields + a price/promo snapshot."""
    sku_config = hit.get("sku_config") or hit.get("sku")
    if not sku_config:
        return None

    rating = hit.get("product_rating") or {}
    slug = hit.get("url")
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


# --------------------------------------------------------------------------- #
# PDP (product detail page RSC flight)
# --------------------------------------------------------------------------- #
def _flight(html: str) -> str:
    out = []
    for m in _PUSH.finditer(html):
        q = html.find('"', m.end())
        if q == -1:
            continue
        try:
            s, _ = _DEC.raw_decode(html, q)
            out.append(s)
        except ValueError:
            pass
    return "".join(out)


def extract_product_object(html: str) -> dict[str, Any] | None:
    """The product dict is the innermost JSON object with a top-level
    ``variants`` key. Scan ``{`` leftwards from the key and raw_decode."""
    flight = _flight(html)
    key = flight.find('"variants"')
    if key == -1:
        return None
    pos = flight.rfind("{", 0, key)
    tries = 0
    while pos != -1 and tries < 8000:
        tries += 1
        try:
            val, end = _DEC.raw_decode(flight, pos)
            if isinstance(val, dict) and "variants" in val and end > key:
                return val
        except ValueError:
            pass
        pos = flight.rfind("{", 0, pos)
    return None


def _images(p: dict) -> list[str] | None:
    urls = p.get("image_urls")
    if urls:
        return urls
    keys = p.get("image_keys")
    if keys:
        return [f"https://f.nooncdn.com/p/{k}.jpg" for k in keys]
    return None


def _dimensions(specs: list | None) -> dict | None:
    if not specs:
        return None
    dims = {
        s.get("code"): s.get("value")
        for s in specs
        if isinstance(s, dict) and s.get("code") and _DIM_RE.search(s["code"])
    }
    return dims or None


def parse_pdp(html: str) -> dict[str, Any] | None:
    """Return {"product": {...}, "variants": [...]} or None if not a PDP."""
    p = extract_product_object(html)
    if not p:
        return None

    sku_config = p.get("sku")
    if not sku_config:
        return None

    specs = p.get("specifications") if isinstance(p.get("specifications"), list) else None

    product = {
        "sku_config": sku_config,
        "name": p.get("product_title"),
        "brand": p.get("brand"),
        "brand_code": p.get("brand_code"),
        "description": p.get("long_description"),
        "pdp_specifications": specs,
        "dimensions": _dimensions(specs),
        "image_urls": _images(p),
        "variant_group": p.get("groups") or None,
    }

    variants = []
    for v in p.get("variants") or []:
        offer = (v.get("offers") or [{}])[0]
        variants.append({
            "sku": v.get("sku"),
            "variant": {
                "label": v.get("variant"),
                "axis": p.get("variants_text"),
                "stock": offer.get("stock"),
                "offer_code": offer.get("offer_code"),
            },
            "price": _num(offer.get("price")),
            "sale_price": _num(offer.get("sale_price")),
            "is_buyable": offer.get("is_buyable"),
            "image_urls": None,
        })

    return {"product": product, "variants": variants}
