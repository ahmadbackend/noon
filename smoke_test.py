"""Production smoke test - proves the Celery/Redis plumbing works WITHOUT
touching noon.com or launching a real browser.

Covered:
  1. deps importable + Redis reachable (redis-py)
  2. fatal-flag set/get/clear
  3. global RateLimiter actually throttles across calls
  4. CookieStore single-flight (Camoufox-equivalent runs exactly ONCE,
     second reader gets the shared cached bundle)
  5. real Celery broker round-trip: spawn a solo worker, run `noon.ping`,
     then hard-kill the worker via the supervisor's kill path

Run:  python smoke_test.py
"""
from __future__ import annotations

import sys
import time

PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((PASS if ok else FAIL, name, detail))
    print(f"[{PASS if ok else FAIL}] {name}" + (f" - {detail}" if detail else ""))


# 1) deps + redis ------------------------------------------------------------
try:
    import celery  # noqa: F401
    import redis    # noqa: F401
    import config
    import shared_state
    pong = shared_state.r().ping()
    check("imports + Redis ping", pong is True, f"redis@{config.REDIS_URL}")
except Exception as exc:  # noqa: BLE001
    check("imports + Redis ping", False, repr(exc))
    print("\nABORT: cannot continue without redis-py + a reachable Redis.")
    sys.exit(1)

# 2) fatal flag --------------------------------------------------------------
try:
    shared_state.clear_fatal()
    before = shared_state.get_fatal()
    shared_state.set_fatal({"task": "smoke", "exception": "boom"})
    mid = shared_state.get_fatal()
    shared_state.clear_fatal()
    after = shared_state.get_fatal()
    check("fatal flag set/get/clear",
          before is None and mid and mid["exception"] == "boom"
          and after is None)
except Exception as exc:  # noqa: BLE001
    check("fatal flag set/get/clear", False, repr(exc))

# 3) rate limiter throttles --------------------------------------------------
try:
    config.GLOBAL_MAX_RPS = 2          # tighten for the test
    rl = shared_state.RateLimiter()
    # drain any leftover pause key + align to a fresh 1s window so the
    # fixed-window math is deterministic (no sub-second start-phase noise)
    shared_state.r().delete(config.PAUSE_KEY)
    time.sleep(1.0 - (time.time() % 1.0))
    t0 = time.time()
    for _ in range(6):                 # 6 @ 2/s, aligned => ~2.0s (2 stalls)
        rl.acquire()
    elapsed = time.time() - t0
    check("global rate limiter throttles", elapsed >= 1.8,
          f"6 acquires @2rps took {elapsed:.2f}s (expected >=1.8s)")
except Exception as exc:  # noqa: BLE001
    check("global rate limiter throttles", False, repr(exc))

# 4) cookie store single-flight ---------------------------------------------
try:
    class FakeProvider:
        available = True
        def __init__(self) -> None:
            self.calls = 0

        def refresh(self) -> dict:
            self.calls += 1
            return {"cookies": {"bm_sv": "x", "n": str(self.calls)},
                    "user_agent": "smoke-UA"}

    shared_state.r().delete(config.COOKIE_KEY, config.COOKIE_LOCK_KEY)
    store = shared_state.CookieStore()
    fp = FakeProvider()
    b1 = store.ensure(fp, force=True)          # must launch (calls -> 1)
    b2 = store.ensure(fp)                      # fresh in Redis -> NO new call
    b3 = store.ensure(fp)                      # still cached
    ok = (fp.calls == 1
          and b1 and b1["user_agent"] == "smoke-UA"
          and b2["cookies"]["n"] == "1"
          and b3["cookies"]["n"] == "1")
    check("cookie store single-flight (Camoufox once)", ok,
          f"provider invoked {fp.calls}x (expected 1)")
    shared_state.r().delete(config.COOKIE_KEY)
except Exception as exc:  # noqa: BLE001
    check("cookie store single-flight (Camoufox once)", False, repr(exc))

# 5) Celery broker round-trip + worker kill ---------------------------------
worker = None
try:
    import supervisor
    from tasks import ping

    # purge stale messages so an old failing task can't poison the run
    try:
        from celery_app import app as capp
        capp.control.purge()
    except Exception:  # noqa: BLE001
        pass

    worker = supervisor.spawn_workers(1)       # 1 solo worker subprocess
    res = ping.delay()
    out, deadline = None, time.time() + 45
    while time.time() < deadline:
        if res.ready():
            out = res.result
            break
        time.sleep(1)
    ok = bool(out) and out.get("pong") is True
    check("Celery broker round-trip (noon.ping)", ok,
          f"result={out}" if out else "TIMEOUT (no worker result in 45s)")
except Exception as exc:  # noqa: BLE001
    check("Celery broker round-trip (noon.ping)", False, repr(exc))
finally:
    if worker:
        supervisor.kill_all(worker, hard=True)
        alive = [p.pid for p in worker if p.poll() is None]
        check("supervisor hard-kills workers", not alive,
              "all workers terminated" if not alive else f"still alive: {alive}")

# summary --------------------------------------------------------------------
n_fail = sum(1 for s, *_ in results if s == FAIL)
print("\n" + "=" * 60)
print(f"SMOKE TEST: {len(results) - n_fail}/{len(results)} passed")
print("=" * 60)
sys.exit(1 if n_fail else 0)
