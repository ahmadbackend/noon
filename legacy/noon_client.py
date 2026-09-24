"""curl_cffi client for the noon.com Egypt catalog API.

Responsibilities:
  * impersonate a real Chrome TLS/JA3 fingerprint (Akamai bot wall),
  * warm up cookies by hitting the homepage first,
  * build the catalog API URL for a category code,
  * fetch + JSON-decode with retries and polite delays,
  * transparently re-warm cookies on a 403 / bot challenge.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Any

from curl_cffi import requests as cffi_requests

import config

log = logging.getLogger("noon.client")


def site_url(code: str) -> str:
    """Public website URL for a category code."""
    return f"{config.SITE_ROOT}/{config.LOCALE_PREFIX}/{code.strip('/')}/"


def api_url(code: str, page: int | None = None) -> str:
    """Catalog API URL for a category code.

    Mirrors the captured requests exactly:
      * alias code (no slash):  .../v3/u/<code>/
      * full path (has slash):  .../v3/u//<code>/   (note the double slash)
    """
    code = code.strip("/")
    # config.CATALOG_API ends with ".../v3/u" (no trailing slash):
    #   alias  -> u/<code>/        (single slash)
    #   path   -> u//<code>/       (double slash, as in the captured request)
    if "/" in code:
        url = f"{config.CATALOG_API}//{code}/"
    else:
        url = f"{config.CATALOG_API}/{code}/"
    if page and page > 1:
        url += f"?page={page}"
    return url


class CatalogClient:
    def __init__(self, cookie_store=None, rate_limiter=None) -> None:
        """cookie_store / rate_limiter: pass the Redis-backed shared objects
        (production / Celery). Left None -> standalone behaviour: this client
        drives Camoufox itself and has no global rate limit."""
        self.session = cffi_requests.Session(
            impersonate=config.IMPERSONATE, proxies=config.proxies)
        self.session.headers.update(config.BASE_HEADERS)
        if config.MANUAL_COOKIE:
            self.session.headers["cookie"] = config.MANUAL_COOKIE
        self._warmed = False
        self._req_count = 0
        # Camoufox driver. With a shared store it is only ever invoked
        # single-flighted from inside store.ensure(); standalone it is
        # called directly here.
        from cookie_provider import CamoufoxCookieProvider
        self._provider = CamoufoxCookieProvider()
        self._store = cookie_store
        self._rl = rate_limiter

    # ------------------------------------------------------------------ #
    def _inject(self, bundle: dict) -> bool:
        """Inject a Camoufox cookie/UA bundle into the curl_cffi session."""
        cookies = bundle.get("cookies") or {}
        if not cookies:
            return False
        for name, value in cookies.items():
            try:
                self.session.cookies.set(name, value, domain=".noon.com")
            except Exception:  # noqa: BLE001
                pass
        ua = bundle.get("user_agent")
        if ua:
            self.session.headers["user-agent"] = ua
        return True

    def warmup(self, force: bool = False) -> None:
        """Load cookies: shared Redis store (single-flight Camoufox) when
        configured, else drive Camoufox directly; curl_cffi homepage GET as
        last-resort fallback."""
        if self._store is not None:
            bundle = self._store.ensure(self._provider, force=force)
        else:
            bundle = self._provider.refresh()
        if bundle and self._inject(bundle):
            self._warmed = True
            self._req_count = 0
            log.info("warm-up OK (%d cookies, shared=%s)",
                     len(self.session.cookies), self._store is not None)
            return
        # Fallback: plain homepage GET (sets bm_* but maybe no guest token).
        try:
            r = self.session.get(
                f"{config.SITE_ROOT}/{config.LOCALE_PREFIX}/",
                timeout=config.REQUEST_TIMEOUT,
            )
            log.info("warm-up via curl_cffi fallback %s (%d cookies)",
                     r.status_code, len(self.session.cookies))
            self._warmed = True
            self._req_count = 0
        except Exception as exc:  # noqa: BLE001
            log.warning("warm-up failed: %s", exc)

    def _sleep(self) -> None:
        time.sleep(max(0.0, config.DELAY_SECONDS + random.uniform(
            -config.DELAY_JITTER, config.DELAY_JITTER)))

    def _on_block(self, ban_safe: bool) -> None:
        """A block / challenge: globally pause (ban safety) then force a
        single-flighted shared cookie refresh."""
        if ban_safe and self._rl is not None:
            self._rl.pause_all(config.BAN_COOLDOWN)
        self._warmed = False
        self.warmup(force=True)

    # ------------------------------------------------------------------ #
    def get_catalog(self, code: str, page: int | None = None) -> dict[str, Any]:
        """GET a category's catalog JSON. Raises RuntimeError on failure."""
        if (config.COOKIE_REFRESH_EVERY
                and self._req_count >= config.COOKIE_REFRESH_EVERY):
            self._warmed = False  # shared store: re-reads Redis, no new browser
        if not self._warmed:
            self.warmup()
        self._req_count += 1

        url = api_url(code, page)
        last_err: str = ""
        for attempt in range(1, config.MAX_RETRIES + 1):
            try:
                if self._rl is not None:           # global ban-safety throttle
                    self._rl.acquire()
                resp = self.session.get(url, timeout=config.REQUEST_TIMEOUT)
                status = resp.status_code
                if status == 200:
                    try:
                        data = resp.json()
                    except Exception:  # noqa: BLE001 - HTML challenge, not JSON
                        last_err = "200 but body is not JSON (bot challenge?)"
                        self._on_block(ban_safe=False)
                    else:
                        if isinstance(data, dict) and "nbHits" in data:
                            self._sleep()
                            return data
                        last_err = f"unexpected JSON shape: keys={list(data)[:6]}"
                elif status in (403, 429, 503):
                    last_err = f"HTTP {status} (blocked/rate-limited)"
                    self._on_block(ban_safe=True)
                else:
                    last_err = f"HTTP {status}"

            except Exception as exc:  # noqa: BLE001 - network/timeout
                last_err = f"{type(exc).__name__}: {exc}"

            backoff = config.RETRY_BACKOFF * attempt + random.uniform(0, 1)
            log.warning("[%s] attempt %d/%d failed: %s -> retry in %.1fs",
                        code, attempt, config.MAX_RETRIES, last_err, backoff)
            time.sleep(backoff)

        raise RuntimeError(f"get_catalog({code!r}) failed: {last_err}")

    def get_html(self, url: str) -> str:
        """GET an SSR page (e.g. a PDP) and return HTML. Same cookie/proxy/
        rate-limit/ban handling as get_catalog. Raises RuntimeError on
        failure. Success = 200 with the Next.js RSC flight present."""
        if (config.COOKIE_REFRESH_EVERY
                and self._req_count >= config.COOKIE_REFRESH_EVERY):
            self._warmed = False
        if not self._warmed:
            self.warmup()
        self._req_count += 1

        last_err = ""
        for attempt in range(1, config.MAX_RETRIES + 1):
            try:
                if self._rl is not None:
                    self._rl.acquire()
                resp = self.session.get(url, timeout=config.REQUEST_TIMEOUT)
                status = resp.status_code
                if status == 200:
                    body = resp.text
                    if "__next_f" in body:
                        self._sleep()
                        return body
                    last_err = "200 but no RSC flight (bot challenge / shell?)"
                    self._on_block(ban_safe=False)
                elif status in (403, 429, 503):
                    last_err = f"HTTP {status} (blocked/rate-limited)"
                    self._on_block(ban_safe=True)
                elif status == 404:
                    raise RuntimeError(f"404 Not Found: {url}")
                else:
                    last_err = f"HTTP {status}"
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = f"{type(exc).__name__}: {exc}"

            backoff = config.RETRY_BACKOFF * attempt + random.uniform(0, 1)
            log.warning("[GET %s] attempt %d/%d: %s -> retry in %.1fs",
                        url[-60:], attempt, config.MAX_RETRIES,
                        last_err, backoff)
            time.sleep(backoff)

        raise RuntimeError(f"get_html({url!r}) failed: {last_err}")

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:  # noqa: BLE001
            pass
