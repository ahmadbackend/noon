"""Production orchestrator for parallel product scraping.

Responsibilities (the three production rules):

  1. KILL-ALL ON ANY FAILURE - if any task raises, or any worker process dies
     unexpectedly, every worker is hard-killed (Windows: taskkill /F /T;
     POSIX: SIGKILL on the process group) and the full traceback is logged so
     you know exactly what broke.
  2. ONE-TIME CAMOUFOX - cookies are primed exactly once here, before any
     worker starts, into the shared Redis store. Workers never launch a
     browser (a forced refresh, if ever needed, is single-flighted in Redis).
  3. GLOBAL RATE LIMIT - enforced inside the workers via the shared Redis
     token bucket (see shared_state.RateLimiter); nothing extra needed here.

Usage:
  python supervisor.py run [--workers N] [--limit N] [--rescrape] [--no-prime]
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import subprocess
import sys
import time

import config
import shared_state
from cookie_provider import CamoufoxCookieProvider
from scrape_products import eligible_category_ids

IS_WIN = os.name == "nt"
LOG_DIR = "logs"
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(os.path.join(LOG_DIR, "supervisor.log"),
                            encoding="utf-8"),
    ],
)
log = logging.getLogger("noon.supervisor")


# --------------------------------------------------------------------------- #
def prime_cookies() -> bool:
    """Launch Camoufox ONCE and fill the shared Redis cookie store."""
    log.info("priming shared cookies via Camoufox (one time) ...")
    provider = CamoufoxCookieProvider()
    if not provider.available:
        log.error("Camoufox not available - aborting")
        return False
    bundle = shared_state.CookieStore().ensure(provider, force=True)
    if not bundle or not bundle.get("cookies"):
        log.error("cookie priming failed - aborting")
        return False
    log.info("shared cookies ready: %d cookies",
             len(bundle.get("cookies") or {}))
    return True


def enqueue(phase: str, limit: int | None, rescrape: bool) -> list:
    if phase == "pdp":
        from enrich_products import eligible_pdp_categories
        from tasks import enrich_category
        cats = eligible_pdp_categories(limit)
        log.info("enqueuing %d PDP-enrich category tasks", len(cats))
        return [enrich_category.delay(cid) for cid, _ in cats]
    from tasks import scrape_category
    cats = eligible_category_ids(rescrape, limit)
    log.info("enqueuing %d listing-scrape category tasks", len(cats))
    return [scrape_category.delay(cat_id) for cat_id, *_ in cats]


def spawn_workers(n: int) -> list[subprocess.Popen]:
    procs: list[subprocess.Popen] = []
    for i in range(n):
        logf = open(os.path.join(LOG_DIR, f"worker{i}.log"), "w",
                    encoding="utf-8")
        cmd = [
            sys.executable, "-m", "celery", "-A", "celery_app", "worker",
            "--loglevel=INFO", "--pool=solo", "--concurrency=1",
            "-n", f"noonW{i}@%h",
        ]
        kwargs = {"stdout": logf, "stderr": subprocess.STDOUT}
        if IS_WIN:
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        procs.append(subprocess.Popen(cmd, **kwargs))
        log.info("spawned worker%d pid=%d", i, procs[-1].pid)
    return procs


def kill_all(procs: list[subprocess.Popen], hard: bool) -> None:
    """pkill -9 equivalent across the whole worker fleet."""
    for p in procs:
        if p.poll() is not None:
            continue
        try:
            if IS_WIN:
                flag = ["/F"] if hard else []
                subprocess.run(["taskkill", "/T", *flag, "/PID", str(p.pid)],
                               capture_output=True)
            elif hard:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            else:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except Exception as exc:  # noqa: BLE001
            log.warning("kill pid=%d failed: %s", p.pid, exc)
    for p in procs:
        try:
            p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass


def _tail(path: str, n: int = 25) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except OSError:
        return "(no log)"


def _report_fatal(reason: str) -> None:
    log.critical("=" * 70)
    log.critical("FATAL: %s -> killing ALL workers", reason)
    info = shared_state.get_fatal()
    if info:
        log.critical("task   : %s", info.get("task"))
        log.critical("args   : %s", info.get("args"))
        log.critical("error  : %s", info.get("exception"))
        log.critical("traceback:\n%s", info.get("traceback"))
    log.critical("=" * 70)


# --------------------------------------------------------------------------- #
def run(phase: str, workers: int, limit: int | None,
        rescrape: bool, prime: bool) -> int:
    log.info("phase = %s", phase)
    shared_state.clear_fatal()
    try:
        shared_state.r().ping()
    except Exception as exc:  # noqa: BLE001
        log.error("Redis not reachable at %s (%s). Start it "
                  "(docker compose up -d redis).", config.REDIS_URL, exc)
        return 2

    if prime and not prime_cookies():
        return 2

    results = enqueue(phase, limit, rescrape)
    if not results:
        log.info("nothing to do - no eligible categories")
        return 0

    procs = spawn_workers(workers)
    rc = 0
    try:
        while True:
            time.sleep(2)

            # rule 1a: a task raised
            if shared_state.get_fatal():
                _report_fatal("a task failed")
                rc = 1
                break

            # rule 1b: a worker process died unexpectedly
            dead = [i for i, p in enumerate(procs) if p.poll() is not None]
            if dead and not all(r.ready() for r in results):
                for i in dead:
                    log.critical("worker%d exited (rc=%s). last log:\n%s",
                                 i, procs[i].returncode,
                                 _tail(os.path.join(LOG_DIR, f"worker{i}.log")))
                _report_fatal("a worker process crashed")
                rc = 1
                break

            # success: every task finished
            done = sum(1 for r in results if r.ready())
            failed = [r for r in results if r.failed()]
            if failed:
                _report_fatal("task result FAILURE")
                rc = 1
                break
            log.info("progress: %d/%d categories done", done, len(results))
            if done == len(results):
                log.info("ALL %d categories scraped - shutting down",
                         len(results))
                break
    except KeyboardInterrupt:
        log.warning("Ctrl-C - killing all workers")
        rc = 130
    finally:
        kill_all(procs, hard=(rc != 0))
        log.info("all workers stopped (exit %d)", rc)
    return rc


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="noon parallel product supervisor")
    sub = p.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("run")
    rp.add_argument("--phase", choices=["products", "pdp"],
                    default="products",
                    help="products = listing scrape; pdp = variant/detail "
                         "enrichment")
    rp.add_argument("--workers", type=int, default=config.WORKER_COUNT)
    rp.add_argument("--limit", type=int, default=None,
                    help="cap number of categories (testing)")
    rp.add_argument("--rescrape", action="store_true",
                    help="re-page categories from page 1 (products phase)")
    rp.add_argument("--no-prime", action="store_true",
                    help="skip Camoufox priming (cookies already in Redis)")
    args = p.parse_args(argv)
    if args.cmd == "run":
        return run(args.phase, args.workers, args.limit,
                   args.rescrape, not args.no_prime)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
