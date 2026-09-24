"""Static configuration for the noon.com (Egypt) category discovery crawler.

Everything that is *stable* across requests lives here. The volatile bits
(Akamai bot cookies, the short-lived ``nguestv2`` guest token) are NOT stored
here on purpose - the client acquires them at runtime via a homepage warm-up.
"""
from __future__ import annotations
from urllib.parse import quote

import os
import uuid

# Load .env (next to this file) into os.environ BEFORE any os.getenv() below.
# Python/os.getenv never auto-reads .env - it must be loaded explicitly.
# override=False => real shell env vars ($env:..) still win over .env.
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
            override=False)

# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
# Override with the NOON_DB_URL env var, e.g.
#   postgresql+psycopg://user:pass@host:5432/dbname
DB_URL: str = os.environ.get(
    "NOON_DB_URL",
    "postgresql+psycopg://postgres:salsabel@localhost:5432/noon",
)

# --------------------------------------------------------------------------- #
# noon endpoints / locale
# --------------------------------------------------------------------------- #
SITE_ROOT = "https://www.noon.com"
LOCALE_PREFIX = "egypt-ar"  # ar-eg locale -> /egypt-ar/<code>/
CATALOG_API = "https://www.noon.com/_vs/nc/mp-customer-catalog-api/api/v3/u"

# A browser-realistic visitor id reused for the whole run.
VISITOR_ID = os.environ.get("NOON_VISITOR_ID") or str(uuid.uuid4())

# Stable request headers lifted from the captured browser requests
# (category_request.txt / fryes_request.txt). Cookies are intentionally
# excluded - the session manages them.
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
OXY_HOST = os.getenv("OXY_HOST")
OXY_USER = os.getenv("OXY_USER")
OXY_PASS = os.getenv("OXY_PASS")


def _build_proxy_user(sessid: str) -> str:
    return f"{OXY_USER}-sessid-{sessid}"


def _build_proxy_url(sessid: str) -> str:
    user = _build_proxy_user(sessid)
    return f"http://{quote(user, safe='-')}:{quote(OXY_PASS, safe='-')}@{OXY_HOST}"


# Only build the proxy if all three creds are present; otherwise run direct
# (no proxy) instead of crashing at import. Set OXY_HOST/OXY_USER/OXY_PASS
# in the environment to enable the Oxylabs proxy.
if OXY_HOST and OXY_USER and OXY_PASS:
    proxies = {
        "http": _build_proxy_url(VISITOR_ID),
        "https": _build_proxy_url(VISITOR_ID),
    }
else:
    proxies = None
    import sys as _sys
    print("WARNING: OXY_HOST/OXY_USER/OXY_PASS not set - running WITHOUT a "
          "proxy (higher ban risk).", file=_sys.stderr)
# Optional: paste a fresh `cookie:` header value here (or set NOON_COOKIE) if
# the warm-up ever stops being enough and you get blocked.
MANUAL_COOKIE: str = os.environ.get("NOON_COOKIE", "")

# curl_cffi browser fingerprint to impersonate.
IMPERSONATE = os.environ.get("NOON_IMPERSONATE", "chrome")

# --------------------------------------------------------------------------- #
# Camoufox cookie harvesting (Akamai bot wall)
# --------------------------------------------------------------------------- #
# Set NOON_CAMOUFOX_HEADFUL=1 to watch the browser (debugging).
CAMOUFOX_HEADLESS = os.environ.get("NOON_CAMOUFOX_HEADFUL", "") != "1"
CAMOUFOX_TIMEOUT_MS = 60_000   # per-page navigation timeout
CAMOUFOX_SETTLE_MS = 4_000     # wait after load so the sensor JS sets cookies
# Re-harvest cookies via Camoufox after this many curl_cffi requests even if
# nothing was blocked (guest token ~5 min TTL). 0 disables periodic refresh.
COOKIE_REFRESH_EVERY = 250

# --------------------------------------------------------------------------- #
# Crawl politeness / resilience
# --------------------------------------------------------------------------- #
REQUEST_TIMEOUT = 30          # seconds
DELAY_SECONDS = 1.0           # base delay between requests
DELAY_JITTER = 0.6            # +/- random jitter added to the delay
MAX_RETRIES = 4               # per-request retry attempts
RETRY_BACKOFF = 2.0           # exponential backoff base (seconds)

# Local capture files used by `--from-samples` (offline bootstrap).
SAMPLE_FILES = [
    "frayes_response.json",
    "category_response.json",
]
HOME_BUNDLE_FILE = "hme_page_query_response_js_budnled.json"

# --------------------------------------------------------------------------- #
# Production: Redis / Celery / shared cookies / global rate limit
# --------------------------------------------------------------------------- #
REDIS_URL = os.environ.get("NOON_REDIS_URL", "redis://localhost:6379/0")

# Celery (Redis broker + result backend live on different logical DBs).
CELERY_BROKER_URL = os.environ.get("NOON_CELERY_BROKER", "redis://localhost:6379/1")
CELERY_RESULT_BACKEND = os.environ.get("NOON_CELERY_BACKEND", "redis://localhost:6379/2")

# How many parallel worker processes the supervisor spawns (solo pool each,
# so this is the real concurrency on Windows).
WORKER_COUNT = int(os.environ.get("NOON_WORKERS", "4"))

# Shared cookie store (Redis). Camoufox is launched ONCE to fill this; all
# workers read it. Considered fresh for COOKIE_TTL seconds (< guest-token
# ~5 min). A forced refresh is single-flighted behind COOKIE_LOCK_KEY.
COOKIE_KEY = "noon:cookies"
COOKIE_LOCK_KEY = "noon:cookies:lock"
COOKIE_TTL = int(os.environ.get("NOON_COOKIE_TTL", "240"))
COOKIE_LOCK_TIMEOUT = 180          # max seconds to hold the Camoufox lock

# Global ban-safety rate limit, enforced across ALL workers via Redis.
GLOBAL_MAX_RPS = float(os.environ.get("NOON_MAX_RPS", "3"))
RL_KEY_PREFIX = "noon:rl:"
PAUSE_KEY = "noon:pause_until"     # all workers idle until this epoch ts
BAN_COOLDOWN = int(os.environ.get("NOON_BAN_COOLDOWN", "90"))  # seconds

# Fail-fast kill switch: any task failure writes the traceback here; the
# supervisor watches it and hard-kills every worker.
FATAL_KEY = "noon:fatal"

