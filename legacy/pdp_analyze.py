"""Decode the Next.js RSC flight from pdp_page.html, isolate the product
object, and dump its shape (variants/specs/description/dims). No network."""
from __future__ import annotations

import json
import re

h = open("pdp_page.html", encoding="utf-8").read()
dec = json.JSONDecoder()

buf = []
for m in re.finditer(r'self\.__next_f\.push\(\[1,', h):
    i = h.find('"', m.end())
    if i == -1:
        continue
    try:
        s, _ = dec.raw_decode(h, i)
        buf.append(s)
    except ValueError:
        pass
flight = "".join(buf)
open("pdp_flight.txt", "w", encoding="utf-8").write(flight)

vi = flight.find('"variants"')

# Scan { positions leftwards from "variants"; the first one that raw_decodes
# into a dict that directly has a "variants" key IS the product object.
def enclosing_object(text: str, key_pos: int) -> str:
    pos = text.rfind("{", 0, key_pos)
    tries = 0
    while pos != -1 and tries < 8000:
        tries += 1
        try:
            val, end = dec.raw_decode(text, pos)
            if isinstance(val, dict) and "variants" in val and end > key_pos:
                return text[pos:end]
        except ValueError:
            pass
        pos = text.rfind("{", 0, pos)
    return ""

obj = enclosing_object(flight, vi)
print("enclosing object len:", len(obj))
try:
    p = json.loads(obj)
    print("PARSED OK. top-level keys:")
    print(sorted(p.keys()))
    open("pdp_product.json", "w", encoding="utf-8").write(
        json.dumps(p, ensure_ascii=False, indent=1))
    v = p.get("variants") or []
    print(f"\nvariants: {len(v)}")
    if v:
        print(json.dumps(v[0], ensure_ascii=False, indent=1)[:1200])
    for k in ("sku_config", "sku", "name", "brand", "brand_code",
              "description", "specifications", "breadcrumbs",
              "image_keys", "product_attributes", "sizes",
              "size_chart", "variant_type", "options"):
        if k in p:
            val = p[k]
            s = json.dumps(val, ensure_ascii=False)
            print(f"\n[{k}] {s[:600]}")
except Exception as exc:  # noqa: BLE001
    print("parse failed:", exc)
    print(obj[:1500])
