"""H2: Web Push fan-out never holds a request for (recipients × devices) push-service round trips.

- One user's devices are sent to in parallel (network calls only; every database write stays on the caller's thread).
- A bulk admin message hands its pushes to Cloud Tasks when PUSH_TASKS_URL is configured (one task per CHUNK
  notifications), so the request only creates the notices. If enqueueing fails they stay `pending` for the hourly
  push_retry job. Without Cloud Tasks the pushes are sent in the request (parallel per device), as before.
- The internal endpoint delivers each notice at most once (claimed with a conditional update) and re-enqueues what does
  not fit in its time budget.
"""
import base64
import json
import threading
import time
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.notifications import dispatch
from apps.notifications.models import Notification, PushSubscription
from apps.notifications.push import deliver, retry_pending
from apps.notifications.services import notify

from .conftest import client_for, make_user
from .test_push import key_pair

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]
BULK = "/api/v1/admin/users/bulk-action"
SECRET = "test-task-secret"
DELAY = 0.2  # a mocked push service round trip


@pytest.fixture(autouse=True)
def keys(settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = key_pair()
    settings.PUSH_TASKS_URL = ""


class SlowPush:
    """pywebpush.webpush that takes DELAY seconds; records the endpoints and the threads it ran on."""

    def __init__(self, monkeypatch, delay=DELAY, fail=None):
        import pywebpush

        self.sent, self.threads, self.fail, self.lock = [], set(), fail or {}, threading.Lock()

        def webpush(subscription_info, data, **kw):
            time.sleep(delay)
            st = self.fail.get(subscription_info["endpoint"])
            if st:
                raise pywebpush.WebPushException("x", response=type("R", (), {"status_code": st})())
            with self.lock:
                self.sent.append(subscription_info["endpoint"])
                self.threads.add(threading.get_ident())

        monkeypatch.setattr(pywebpush, "webpush", webpush)


class FakeTasks:
    """Cloud Tasks API double: records the tasks the app creates; no network."""

    def __init__(self, monkeypatch, settings, status=200):
        settings.PUSH_TASKS_URL = "https://app.example.test/api/v1/internal/push-dispatch"
        settings.REMINDER_TASKS_QUEUE = "projects/p/locations/r/queues/q"
        settings.REMINDER_TASKS_SECRET = SECRET
        self.tasks, self.status = [], status
        monkeypatch.setattr("apps.scheduling.alarm._token", lambda: "token")

        def post(url, json=None, headers=None, timeout=None):
            self.tasks.append((url, json))
            return type("R", (), {"status_code": self.status, "text": ""})()

        monkeypatch.setattr(dispatch.requests, "post", post)

    def ids(self):
        out = []
        for _, t in self.tasks:
            req = t["task"]["httpRequest"]
            assert req["headers"]["X-Halqa-Task"] == SECRET and req["url"].endswith("/internal/push-dispatch")
            out.append(json.loads(base64.b64decode(req["body"]))["ids"])
        return out


def devices(user, n):
    return [PushSubscription.objects.create(user=user, endpoint=f"https://push.example.test/{user.pk}/{i}", p256dh="BPk3", auth="a1")
            for i in range(n)]


def students(n):
    out = []
    for i in range(n):
        u = make_user(f"fan{i}@x.test")
        devices(u, 1)
        out.append(u)
    return out


def bulk_notify(world, ids):
    return client_for(world.admin).post(BULK, {"action": "notify", "ids": ids,
                                               "params": {"title": "تنبيه من الإدارة", "body": "الحلقة غدًا بعد العصر"}}, format="json")


# ---- one user, several devices ---------------------------------------------------------------------------------------
def test_one_users_devices_are_sent_in_parallel(world, monkeypatch):
    push = SlowPush(monkeypatch)
    devices(world.s1, 4)
    t = time.monotonic()
    n = notify(world.s1, "review_due", "x", dedupe="par")
    took = time.monotonic() - t
    n.refresh_from_db()
    assert len(push.sent) == 4 and n.push_status == "sent"
    assert took < 2.5 * DELAY, took          # one round trip, not four (4 × 0.2 s = 0.8 s before)
    assert len(push.threads) > 1


def test_parallel_results_are_recorded_per_device(world, monkeypatch):
    subs = devices(world.s1, 3)
    SlowPush(monkeypatch, delay=0.05, fail={subs[0].endpoint: 410, subs[1].endpoint: 503})
    n = notify(world.s1, "review_due", "x", dedupe="mixed")
    n.refresh_from_db()
    assert not PushSubscription.objects.filter(pk=subs[0].pk).exists()                     # gone: removed
    assert PushSubscription.objects.get(pk=subs[1].pk).last_failure == "push_service"      # temporary: kept
    assert PushSubscription.objects.get(pk=subs[2].pk).last_success_at is not None
    assert n.push_status == "retry" and n.push_targets == [subs[1].pk]


def test_a_single_device_is_sent_on_the_callers_thread(world, monkeypatch):
    push = SlowPush(monkeypatch, delay=0)
    devices(world.s1, 1)
    notify(world.s1, "review_due", "x", dedupe="one")
    assert push.threads == {threading.get_ident()}


# ---- bulk message ----------------------------------------------------------------------------------------------------
def test_bulk_message_without_cloud_tasks_is_sent_in_the_request(world, monkeypatch):
    push = SlowPush(monkeypatch, delay=0.01)
    us = students(5)
    assert bulk_notify(world, [u.pk for u in us]).json()["success"] == 5
    assert len(push.sent) == 5
    assert set(Notification.objects.filter(kind="admin_message").values_list("push_status", flat=True)) == {"sent"}


def test_bulk_message_with_cloud_tasks_returns_without_pushing(world, monkeypatch, settings):
    push = SlowPush(monkeypatch)
    tasks = FakeTasks(monkeypatch, settings)
    monkeypatch.setattr(dispatch, "CHUNK", 4)
    us = students(10)
    t = time.monotonic()
    r = bulk_notify(world, [u.pk for u in us])
    took = time.monotonic() - t
    assert r.status_code == 200 and r.json()["success"] == 10
    assert push.sent == [] and took < 10 * DELAY, took        # 10 × 0.2 s = 2 s of pushes before
    chunks = tasks.ids()
    assert [len(c) for c in chunks] == [4, 4, 2]
    mine = set(Notification.objects.filter(kind="admin_message").values_list("pk", flat=True))
    assert {pk for c in chunks for pk in c} == mine and len(mine) == 10
    assert set(Notification.objects.filter(pk__in=mine).values_list("push_status", flat=True)) == {"pending"}


def test_enqueue_failure_leaves_the_notices_for_the_hourly_job(world, monkeypatch, settings):
    push = SlowPush(monkeypatch, delay=0)
    FakeTasks(monkeypatch, settings, status=503)
    us = students(3)
    assert bulk_notify(world, [u.pk for u in us]).json()["success"] == 3
    assert push.sent == []
    assert set(Notification.objects.filter(kind="admin_message").values_list("push_status", flat=True)) == {"pending"}
    out = retry_pending(now=timezone.now() + timedelta(minutes=6))
    assert out["retried"] == 3 and len(push.sent) == 3


# ---- the internal endpoint -------------------------------------------------------------------------------------------
def pending(world, n):
    us = students(n)
    return [Notification.objects.create(recipient=u, kind="admin_message", title="t", dedupe_key=f"p{u.pk}", push_status="pending").pk
            for u in us]


def call(ids, secret=SECRET):
    from rest_framework.test import APIClient

    return APIClient().post("/api/v1/internal/push-dispatch", {"ids": ids}, format="json", HTTP_X_HALQA_TASK=secret)


def test_endpoint_needs_the_shared_secret(world, monkeypatch, settings):
    push = SlowPush(monkeypatch, delay=0)
    FakeTasks(monkeypatch, settings)
    ids = pending(world, 1)
    assert call(ids, secret="wrong").status_code == 404
    assert call(ids, secret="").status_code == 404
    settings.REMINDER_TASKS_SECRET = ""
    assert call(ids, secret="").status_code == 404
    assert push.sent == []


def test_endpoint_delivers_each_notice_once(world, monkeypatch, settings):
    push = SlowPush(monkeypatch, delay=0)
    FakeTasks(monkeypatch, settings)
    ids = pending(world, 3)
    r = call(ids + ["x", -1])
    assert r.status_code == 200 and r.json() == {"processed": 3, "remaining": 0}
    assert len(push.sent) == 3
    assert call(ids).json() == {"processed": 3, "remaining": 0} and len(push.sent) == 3   # a task retry sends nothing again


def test_endpoint_reenqueues_what_does_not_fit_its_time_budget(world, monkeypatch, settings):
    push = SlowPush(monkeypatch, delay=0.05)
    tasks = FakeTasks(monkeypatch, settings)
    monkeypatch.setattr(dispatch, "BUDGET_SECONDS", 0.01)
    ids = pending(world, 3)
    assert call(ids).json() == {"processed": 1, "remaining": 2}
    assert len(push.sent) == 1 and tasks.ids() == [ids[1:]]
