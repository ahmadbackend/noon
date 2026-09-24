"""Static configuration for the noon.com (Egypt) crawler plugin.

Everything that is *stable* across requests lives here. The volatile bits
(Akamai bot cookies, the short-lived ``nguestv2`` guest token) are NOT stored
here on purpose - the client acquires them at runtime via a homepage warm-up.

Ported from the original top-level `config.py`.
"""
from __future__ import annotations

import os
import uuid
from urllib.parse import quote

from django.conf import settings

STORE_SLUG = "noon"

SITE_ROOT = "https://www.noon.com"
LOCALE_PREFIX = "egypt-ar"  # ar-eg locale -> /egypt-ar/<code>/
CATALOG_API = "https://www.noon.com/_vs/nc/mp-customer-catalog-api/api/v3/u"

# A browser-realistic visitor id reused for the whole process lifetime.
VISITOR_ID = os.environ.get("NOON_VISITOR_ID") or str(uuid.uuid4())

# Stable request headers lifted from captured browser requests. Cookies are
# intentionally excluded - the session manages them.
BASE_HEADERS: dict[str, str] = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9,ar-SA;q=0.8,ar;q=0.7",
    "cache-control": "no-cache",
    "pragma": "no-cache",
    "dnt": "1",
    "priority": "u=1, i",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "x-cms": "v2",
    "x-content": "desktop",
    "x-ecom-zonecode": "EG-CAI-S10",
    "x-lat": "300631437",
    "x-lng": "312205224",
    "x-locale": "ar-eg",
    "x-mp-country": "eg",
    "x-platform": "web",
    "x-visitor-id": VISITOR_ID,
    "referer": f"{SITE_ROOT}/{LOCALE_PREFIX}/",
}

OXY_HOST = os.environ.get("OXY_HOST")
OXY_USER = os.environ.get("OXY_USER")
OXY_PASS = os.environ.get("OXY_PASS")


def _build_proxy_user(sessid: str) -> str:
    return f"{OXY_USER}-sessid-{sessid}"


def _build_proxy_url(sessid: str) -> str:
    user = _build_proxy_user(sessid)
    return f"http://{quote(user, safe='-')}:{quote(OXY_PASS, safe='-')}@{OXY_HOST}"


# Only build the proxy if all three creds are present; otherwise run direct
# (no proxy) instead of crashing at import.
if OXY_HOST and OXY_USER and OXY_PASS:
    PROXIES = {
        "http": _build_proxy_url(VISITOR_ID),
        "https": _build_proxy_url(VISITOR_ID),
    }
else:
    PROXIES = None

MANUAL_COOKIE: str = os.environ.get("NOON_COOKIE", "")
IMPERSONATE = os.environ.get("NOON_IMPERSONATE", "chrome")

# --------------------------------------------------------------------------- #
# Camoufox cookie harvesting (Akamai bot wall)
# --------------------------------------------------------------------------- #
CAMOUFOX_HEADLESS = os.environ.get("NOON_CAMOUFOX_HEADFUL", "") != "1"
CAMOUFOX_TIMEOUT_MS = 60_000
CAMOUFOX_SETTLE_MS = 4_000
COOKIE_REFRESH_EVERY = 250

# --------------------------------------------------------------------------- #
# Crawl politeness / resilience
# --------------------------------------------------------------------------- #
REQUEST_TIMEOUT = 30
DELAY_SECONDS = 1.0
DELAY_JITTER = 0.6
MAX_RETRIES = 4
RETRY_BACKOFF = 2.0

# --------------------------------------------------------------------------- #
# Ban-safety knobs shared via crawlers.shared_state
# --------------------------------------------------------------------------- #
COOKIE_TTL = int(os.environ.get("NOON_COOKIE_TTL", "240"))
COOKIE_LOCK_TIMEOUT = 180
GLOBAL_MAX_RPS = float(os.environ.get("NOON_MAX_RPS", "3"))
BAN_COOLDOWN = int(os.environ.get("NOON_BAN_COOLDOWN", "90"))

# Categories only fully coverable from the listing API (it caps at 10 pages).
MAX_PRODUCTS = int(os.environ.get("NOON_MAX_PRODUCTS", "500"))

# Bootstrap entry points for category discovery. BFS expands from here; each
# one only needs to belong to a department for that department's whole tree
# to be harvested (see crawler.py::discover_categories).
SEED_CODES: list[str] = [
    "eg-kids-clothing",
    "home-and-kitchen/home-appliances-31235/small-appliances/fryers",
    "fashion",
    "baby-products",
    "toys-and-games",
    "home-and-kitchen",
]
