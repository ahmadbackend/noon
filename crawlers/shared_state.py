"""Cross-worker shared state in Redis, generic across crawler plugins.

Ported from the original `shared_state.py`, generalized so every key is
namespaced by `store_slug` instead of hardcoded to noon — two sites can run
concurrent crawls without clashing.

Three concerns live here, shared by any BaseCrawler implementation that opts
in (see `crawlers/noon/client.py` for how noon uses them):

  * CookieStore   - a browser-driven cookie harvester (e.g. Camoufox) is
    launched ONCE per store to fill a shared cookie bundle; every worker
    reads it. A forced refresh is single-flighted behind a Redis lock.
  * RateLimiter   - a global token bucket so the *combined* request rate of
    all workers for one store stays under a configured cap (ban safety),
    plus a global pause every worker honors after repeated blocks.
"""
from __future__ import annotations

import json
import logging
import random
import time

import redis
from django.conf import settings

log = logging.getLogger("crawlers.shared_state")

_client: redis.Redis | None = None


def r() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    return _client


# --------------------------------------------------------------------------- #
# Shared cookie store
# --------------------------------------------------------------------------- #
class CookieStore:
    """Redis-backed {cookies, user_agent, ts}, namespaced per store. Single-flight refresh."""

    def __init__(self, store_slug: str, ttl: int = 240, lock_timeout: int = 180) -> None:
        self.store_slug = store_slug
        self.ttl = ttl
        self.lock_timeout = lock_timeout

    @property
    def _key(self) -> str:
        return f"crawl:{self.store_slug}:cookies"

    @property
    def _lock_key(self) -> str:
        return f"crawl:{self.store_slug}:cookies:lock"

    def get_bundle(self) -> dict | None:
        raw = r().get(self._key)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def _fresh(self, bundle: dict | None) -> bool:
        return bool(bundle) and (time.time() - bundle.get("ts", 0) < self.ttl)

    def ensure(self, provider, force: bool = False) -> dict | None:
        """Return a fresh cookie bundle, refreshing at most once across the
        whole fleet for this store. `provider` exposes `.refresh()`."""
        if not force:
            b = self.get_bundle()
            if self._fresh(b):
                return b

        lock = r().lock(
            self._lock_key, timeout=self.lock_timeout,
            blocking=True, blocking_timeout=self.lock_timeout,
        )
        if not lock.acquire():
            log.warning("[%s] cookie lock timeout - using whatever is in Redis", self.store_slug)
            return self.get_bundle()
        try:
            b = self.get_bundle()
            if self._fresh(b):
                log.info("[%s] cookies already refreshed by another worker", self.store_slug)
                return b
            log.info("[%s] refreshing shared cookies ...", self.store_slug)
            bundle = provider.refresh()
            if not bundle:
                log.error("[%s] cookie refresh returned nothing", self.store_slug)
                return self.get_bundle()
            bundle["ts"] = time.time()
            r().set(self._key, json.dumps(bundle))
            log.info("[%s] shared cookies refreshed (%d cookies)",
                     self.store_slug, len(bundle.get("cookies") or {}))
            return bundle
        finally:
            try:
                lock.release()
            except redis.exceptions.LockError:
                pass


# --------------------------------------------------------------------------- #
# Global rate limit + pause (ban safety), namespaced per store
# --------------------------------------------------------------------------- #
class RateLimiter:
    """Fixed-window token bucket shared by all workers via Redis."""

    def __init__(self, store_slug: str, max_rps: float = 3.0) -> None:
        self.store_slug = store_slug
        self.max_rps = max_rps

    @property
    def _pause_key(self) -> str:
        return f"crawl:{self.store_slug}:pause_until"

    @property
    def _rl_prefix(self) -> str:
        return f"crawl:{self.store_slug}:rl:"

    def acquire(self) -> None:
        while True:
            pu = r().get(self._pause_key)
            if pu:
                remaining = float(pu) - time.time()
                if remaining > 0:
                    log.info("[%s] global pause active, sleeping %.0fs",
                             self.store_slug, min(remaining, 10))
                    time.sleep(min(remaining, 10))
                    continue

            now = time.time()
            sec = int(now)
            key = f"{self._rl_prefix}{sec}"
            n = r().incr(key)
            if n == 1:
                r().expire(key, 2)
            if n <= self.max_rps:
                return
            time.sleep(max(0.0, (sec + 1) - now) + random.uniform(0, 0.05))

    def pause_all(self, seconds: int) -> None:
        until = time.time() + seconds
        r().set(self._pause_key, until, ex=seconds + 5)
        log.warning("[%s] BAN-SAFETY: pausing all workers for %ds", self.store_slug, seconds)
