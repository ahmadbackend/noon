"""One-shot PDP discovery probe (NO proxy, single product).

Automates what DevTools should have shown: drive Camoufox to the product
page, record every network response, and dump the JSON call(s) that carry
the variants + the rendered HTML (noon SSR-embeds product JSON for SEO).

Outputs:
  pdp_page.html              - rendered product page
  pdp_responses_index.txt    - every captured response (url/status/type/len)
  pdp_candidate_*.json       - JSON responses that mention the sku/variants
"""
from __future__ import annotations

import json
import re
import sys

import config

PRODUCT_URL = (
    "https://www.noon.com/egypt-ar/"
    "now-shoes-men-causal-no1/Z9243E5AA233C4105D2EBZ/p/"
)
SKU = "Z9243E5AA233C4105D2EBZ"
HINTS = ("variant", "configurable", "size", "colour", "color",
         "offers", SKU.lower())


def main() -> int:
    from camoufox.sync_api import Camoufox

    captured: list[dict] = []

    print(f"probing {PRODUCT_URL} (no proxy) ...")
    with Camoufox(
        headless=config.CAMOUFOX_HEADLESS,
        geoip=True,
        os=["windows"],
        humanize=True,
        locale="ar-EG",
        # explicitly NO proxy
    ) as browser:
        page = browser.new_page()

        def on_response(resp):
            try:
                ct = resp.headers.get("content-type", "")
                rec = {"url": resp.url, "status": resp.status, "ct": ct}
                if "json" in ct or resp.url.rstrip("/").endswith(
                        (SKU, "p", "json")):
                    try:
                        body = resp.text()
                    except Exception:  # noqa: BLE001
                        body = ""
                    rec["len"] = len(body)
                    low = body.lower()
                    if body and any(h in low for h in HINTS):
                        rec["body"] = body
                    captured.append(rec)
                else:
                    rec["len"] = None
                    captured.append(rec)
            except Exception as exc:  # noqa: BLE001
                captured.append({"url": getattr(resp, "url", "?"),
                                 "error": repr(exc)})

        page.on("response", on_response)
        try:
            page.goto(PRODUCT_URL, wait_until="domcontentloaded",
                      timeout=config.CAMOUFOX_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001
            print("goto warning:", exc)
        page.wait_for_timeout(8000)  # let lazy variant/XHR calls fire
        html = page.content()

    with open("pdp_page.html", "w", encoding="utf-8") as fh:
        fh.write(html)

    with open("pdp_responses_index.txt", "w", encoding="utf-8") as fh:
        for r in captured:
            fh.write(f"{r.get('status','?'):>4} {str(r.get('len')):>8}  "
                     f"{r.get('ct','')[:40]:<40} {r['url']}\n")

    n = 0
    for r in captured:
        if "body" in r:
            n += 1
            with open(f"pdp_candidate_{n}.json", "w", encoding="utf-8") as fh:
                fh.write(r["body"])
            print(f"CANDIDATE {n}: {r['status']} {r.get('len')}b  {r['url']}")

    # Fallback: product JSON embedded in the page (JSON-LD / Next RSC).
    ld = re.findall(
        r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>',
        html, re.S)
    prod_ld = [b for b in ld if '"Product"' in b or SKU in b]
    if prod_ld:
        with open("pdp_jsonld.json", "w", encoding="utf-8") as fh:
            fh.write("\n\n".join(prod_ld))
        print(f"JSON-LD product blocks: {len(prod_ld)} -> pdp_jsonld.json")

    print(f"\ncaptured {len(captured)} responses, {n} JSON candidates")
    print(f"sku present in HTML: {SKU in html}  "
          f"'__next_f' chunks: {html.count('__next_f')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
