"""Parse a noon product page (PDP).

noon's PDP is a Next.js App-Router page: the full product object - incl.
variants, groups (colour siblings), specifications and description - is
SSR-embedded in the RSC flight (`self.__next_f.push([1,"..."])` chunks) of
the HTML. No JSON API to call; a plain HTTP GET of the page is enough.

Pure functions only - unit-testable offline against pdp_page.html.
"""
from __future__ import annotations

import json
import re
from typing import Any

_DEC = json.JSONDecoder()
_PUSH = re.compile(r'self\.__next_f\.push\(\[1,')

# spec codes that represent physical dimensions / size / weight
_DIM_RE = re.compile(
    r"dimension|width|height|depth|length|weight|diameter|capacity|"
    r"\bsize\b|volume|measurement",
    re.I,
)


def _flight(html: str) -> str:
    """Concatenate the decoded RSC flight string from all push() chunks."""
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
    """The product dict is the innermost JSON object that has a top-level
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


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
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

    specs = p.get("specifications") if isinstance(
        p.get("specifications"), list) else None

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
