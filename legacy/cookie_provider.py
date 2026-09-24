"""Camoufox-based cookie provider.

noon.com sits behind Akamai Bot Manager. curl_cffi alone gets the right TLS
fingerprint but not always a valid `bm_*` / guest-token cookie set. Camoufox
(a hardened Firefox) clears the JS bot challenge; we drive it once at start
(and again whenever the API blocks us), scrape the resulting cookies + the
exact user-agent, and inject them into the curl_cffi session.
"""
from __future__ import annotations

import logging
import threading

import config

log = logging.getLogger("noon.cookies")

# Pages to visit so Akamai sets the full cookie set incl. the guest token.
_WARMUP_URLS = [
    f"{config.SITE_ROOT}/{config.LOCALE_PREFIX}/",
    f"{config.SITE_ROOT}/{config.LOCALE_PREFIX}/eg-kids-clothing/",
]


class CamoufoxCookieProvider:
    """Returns a fresh {cookies: {...}, user_agent: str} bundle on demand."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.available = self._probe()

    @staticmethod
    def _probe() -> bool:
        try:
            import camoufox.sync_api  # noqa: F401
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("camoufox unavailable (%s) - will fall back to "
                        "curl_cffi homepage warm-up", exc)
            return False

    def refresh(self) -> dict | None:
        """Launch Camoufox, warm up, return cookies + UA. None on failure."""
        if not self.available:
            return None
        # Serialize: never run two browsers at once.
        with self._lock:
            try:
                return self._do_refresh()
            except Exception as exc:  # noqa: BLE001
                log.error("camoufox refresh failed: %s", exc)
                return None

    def _do_refresh(self) -> dict | None:
        from camoufox.sync_api import Camoufox

        log.info("launching camoufox to harvest cookies ...")
        with Camoufox(
            headless=config.CAMOUFOX_HEADLESS,
            geoip=True,                 # match an EG exit IP locale/timezone
            os=["windows"],
            humanize=True,
            locale="ar-EG",
        ) as browser:
            page = browser.new_page()
            for url in _WARMUP_URLS:
                try:
                    page.goto(url, wait_until="domcontentloaded",
                              timeout=config.CAMOUFOX_TIMEOUT_MS)
                    # let the Akamai sensor JS post + set cookies
                    page.wait_for_timeout(config.CAMOUFOX_SETTLE_MS)
                except Exception as exc:  # noqa: BLE001
                    log.warning("camoufox goto %s failed: %s", url, exc)

            raw = page.context.cookies()
            user_agent = page.evaluate("() => navigator.userAgent")

        cookies = {
            c["name"]: c["value"]
            for c in raw
            if "noon.com" in (c.get("domain") or "")
        }
        if not cookies:
            log.warning("camoufox returned no noon cookies")
            return None
        log.info("camoufox harvested %d cookies (bm_sv=%s)",
                 len(cookies), "yes" if "bm_sv" in cookies else "no")
        return {"cookies": cookies, "user_agent": user_agent}
