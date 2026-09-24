"""Celery application + fail-fast wiring.

Design choice: this pipeline must STOP on the first failure (the supervisor
then hard-kills every worker), so retries/acks-late recovery are deliberately
disabled. A `task_failure` signal records the traceback in Redis; the
supervisor watches that key.
"""
from __future__ import annotations

import logging

from celery import Celery
from celery.signals import task_failure

import config
import shared_state

log = logging.getLogger("noon.celery")

app = Celery(
    "noon",
    broker=config.CELERY_BROKER_URL,
    backend=config.CELERY_RESULT_BACKEND,
    include=["tasks"],
)

app.conf.update(
    task_acks_late=False,                 # fail-fast, not at-least-once
    task_reject_on_worker_lost=False,
    task_default_retry_delay=0,
    task_annotations={"*": {"max_retries": 0}},
    worker_prefetch_multiplier=1,         # one category at a time per worker
    worker_max_tasks_per_child=200,       # recycle to bound memory leaks
    task_track_started=True,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
)


@task_failure.connect
def _on_task_failure(sender=None, task_id=None, exception=None,
                     args=None, einfo=None, **_):
    """Any task error -> record traceback in Redis for the supervisor."""
    tb = str(getattr(einfo, "traceback", "") or exception)
    payload = {
        "task": getattr(sender, "name", str(sender)),
        "task_id": task_id,
        "args": args,
        "exception": repr(exception),
        "traceback": tb,
    }
    log.critical("TASK FAILED %s args=%s\n%s",
                 payload["task"], args, tb)
    try:
        shared_state.set_fatal(payload)
    except Exception:  # noqa: BLE001 - never mask the original failure
        log.exception("failed to publish fatal flag")


# Ensure tasks are imported when run as `celery -A celery_app`.
import tasks  # noqa: E402,F401
