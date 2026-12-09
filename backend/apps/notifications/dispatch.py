"""Bulk Web Push fan-out off the request path (H2).

A bulk admin message (up to MAX_FILTERED recipients) creates its in-app notices in the request, marked `pending`, and
then calls dispatch() with their ids:

- Cloud Tasks configured (PUSH_TASKS_URL, plus the queue and the shared secret of the session-reminder alarm):
  one task per CHUNK notices is created. Each calls POST /api/v1/internal/push-dispatch (header X-Halqa-Task), which
  sends them within BUDGET_SECONDS and re-enqueues the rest. Cloud Run gives that request its own CPU, so nothing runs
  after a response. If creating a task fails, its notices stay `pending` and the hourly push_retry job sends them.
- Not configured: the pushes are sent in the request, as before (each user's devices in parallel; push.send_many).

Each notice is claimed with a conditional update before it is sent, so a task that Cloud Tasks retries, or a task
overlapping the hourly job, never sends the same notice twice.

Configuration (deploy/gcp-reminders.sh creates the queue and the secret; nothing is printed):
- PUSH_TASKS_URL: https://<service>/api/v1/internal/push-dispatch  (empty = send in the request)
- PUSH_TASKS_QUEUE: optional; a queue of its own is recommended (default: REMINDER_TASKS_QUEUE)
- REMINDER_TASKS_SECRET: the shared secret, sent as X-Halqa-Task and checked by the endpoint
"""
from __future__ import annotations

import base64
import json
import logging
import time

import requests
from django.conf import settings
from django.utils import timezone

log = logging.getLogger(__name__)

CHUNK = 100            # notices per task
BUDGET_SECONDS = 50    # per task request (Cloud Run's request timeout is 120 s); the rest goes to a new task


def _queue() -> str:
    return getattr(settings, "PUSH_TASKS_QUEUE", "") or getattr(settings, "REMINDER_TASKS_QUEUE", "")


def tasks_configured() -> bool:
    return bool(getattr(settings, "PUSH_TASKS_URL", "") and _queue() and getattr(settings, "REMINDER_TASKS_SECRET", ""))


def enqueue(ids: list[int]) -> bool:
    """One Cloud Task that delivers these notices. False (logged) when the task could not be created."""
    from apps.scheduling.alarm import _token

    body = base64.b64encode(json.dumps({"ids": list(ids)}).encode()).decode()
    task = {"task": {"httpRequest": {"httpMethod": "POST", "url": settings.PUSH_TASKS_URL, "body": body, "headers": {
        "Content-Type": "application/json", "X-Halqa-Task": settings.REMINDER_TASKS_SECRET}}}}
    try:
        r = requests.post(f"https://cloudtasks.googleapis.com/v2/{_queue()}/tasks", json=task,
                          headers={"Authorization": f"Bearer {_token()}"}, timeout=5)
        if r.status_code == 200:
            return True
        log.warning("push_task_failed", extra={"status": r.status_code, "count": len(ids)})
    except Exception as e:  # noqa: BLE001 — the notices stay pending for the hourly job
        log.warning("push_task_failed", extra={"error": type(e).__name__, "count": len(ids)})
    return False


def deliver_ids(ids: list[int], *, budget: float | None = None) -> list[int]:
    """Send these pending notices (each claimed first; one already claimed or sent is skipped). With a budget, stops
    starting new ones once it is used up (always at least one) and returns the ids not reached."""
    from .models import Notification
    from .push import deliver

    started = time.monotonic()
    for i, pk in enumerate(ids):
        if budget is not None and i and time.monotonic() - started >= budget:
            return list(ids[i:])
        if not Notification.objects.filter(pk=pk, push_status="pending", push_at__isnull=True).update(push_at=timezone.now()):
            continue
        n = Notification.objects.filter(pk=pk).first()
        try:
            deliver(n)  # generic text only; never raises
        except Exception:  # noqa: BLE001
            log.exception("push_dispatch_failed")
    return []


def dispatch(ids: list[int]) -> str:
    """Send the pushes of these just-created `pending` notices. Returns how: "tasks", "deferred" (a task could not be
    created: the hourly job sends those), "inline" (no Cloud Tasks: sent in this request) or "none"."""
    ids = list(ids)
    if not ids:
        return "none"
    if not tasks_configured():
        deliver_ids(ids)
        return "inline"
    ok = [enqueue(ids[k:k + CHUNK]) for k in range(0, len(ids), CHUNK)]
    log.info("push_tasks", extra={"notices": len(ids), "tasks": len(ok), "failed": ok.count(False)})
    return "tasks" if all(ok) else "deferred"
