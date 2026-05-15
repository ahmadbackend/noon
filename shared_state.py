"""Cross-worker shared state in Redis.

Three production concerns live here:

  * CookieStore - Camoufox is launched ONCE to fill a shared cookie bundle;
    every worker reads it. A forced refresh is single-flighted behind a Redis
    lock, so even on a block only one browser ever runs at a time.
  * RateLimiter - a global token bucket so the *combined* request rate of all
    workers stays under GLOBAL_MAX_RPS (ban safety), plus a global pause that
    every worker honors after repeated blocks.
  * fatal flag - any task failure records its traceback here; the supervisor
    watches it and hard-kills the whole pool.
"""
from __future__ import annotations

import json
import logging
import random
import time

import redis

import config

log = logging.getLogger("noon.shared")

_client: redis.Redis | None = None


def r() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(config.REDIS_URL, decode_responses=True)
    return _client


# --------------------------------------------------------------------------- #
# Shared cookie store
# --------------------------------------------------------------------------- #
class CookieStore:
    """Redis-backed {cookies, user_agent, ts}. Single-flight refresh."""

    def get_bundle(self) -> dict | None:
        raw = r().get(config.COOKIE_KEY)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _fresh(bundle: dict | None) -> bool:
        return bool(bundle) and (time.time() - bundle.get("ts", 0)
                                 < config.COOKIE_TTL)

    def ensure(self, provider, force: bool = False) -> dict | None:
        """Return a fresh cookie bundle, refreshing via Camoufox at most once
        across the whole fleet. `provider` is a CamoufoxCookieProvider."""
        if not force:
            b = self.get_bundle()
            if self._fresh(b):
                return b

        lock = r().lock(
            config.COOKIE_LOCK_KEY,
            timeout=config.COOKIE_LOCK_TIMEOUT,
            blocking=True,
            blocking_timeout=config.COOKIE_LOCK_TIMEOUT,
        )
        if not lock.acquire():
            log.warning("cookie lock timeout - using whatever is in Redis")
            return self.get_bundle()
        try:
            # Someone else may have refreshed while we waited for the lock.
            b = self.get_bundle()
            if self._fresh(b):
                log.info("cookies already refreshed by another worker")
                return b
            log.info("launching Camoufox to refresh shared cookies ...")
            bundle = provider.refresh()
            if not bundle:
                log.error("Camoufox refresh returned nothing")
                return self.get_bundle()
            bundle["ts"] = time.time()
            r().set(config.COOKIE_KEY, json.dumps(bundle))
            log.info("shared cookies refreshed (%d cookies)",
                     len(bundle.get("cookies") or {}))
            return bundle
        finally:
            try:
                lock.release()
            except redis.exceptions.LockError:
                pass


# --------------------------------------------------------------------------- #
# Global rate limit + pause (ban safety)
# --------------------------------------------------------------------------- #
class RateLimiter:
    """Fixed-window token bucket shared by all workers via Redis."""

    def acquire(self) -> None:
        while True:
            # 1) honor a global pause set after repeated blocks
            pu = r().get(config.PAUSE_KEY)
            if pu:
                remaining = float(pu) - time.time()
                if remaining > 0:
                    log.info("global pause active, sleeping %.0fs",
                             min(remaining, 10))
                    time.sleep(min(remaining, 10))
                    continue

            # 2) per-second global budget
            now = time.time()
            sec = int(now)
            key = f"{config.RL_KEY_PREFIX}{sec}"
            n = r().incr(key)
            if n == 1:
                r().expire(key, 2)
            if n <= config.GLOBAL_MAX_RPS:
                return
            time.sleep(max(0.0, (sec + 1) - now) + random.uniform(0, 0.05))

    @staticmethod
    def pause_all(seconds: int) -> None:
        until = time.time() + seconds
        r().set(config.PAUSE_KEY, until, ex=seconds + 5)
        log.warning("BAN-SAFETY: pausing all workers for %ds", seconds)


# --------------------------------------------------------------------------- #
# Fail-fast flag
# --------------------------------------------------------------------------- #
def set_fatal(payload: dict) -> None:
    try:
        r().set(config.FATAL_KEY, json.dumps(payload, default=str))
    except redis.exceptions.RedisError:
        log.exception("could not write fatal flag")


def get_fatal() -> dict | None:
    raw = r().get(config.FATAL_KEY)
    return json.loads(raw) if raw else None


def clear_fatal() -> None:
    r().delete(config.FATAL_KEY)
