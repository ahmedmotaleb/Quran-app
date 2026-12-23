"""Pack prompt 18 (Web Push): off without keys; opt-in/out per device; generic lock-screen text; gone endpoints removed."""
import json

import pytest

from apps.notifications.models import Notification, PushSubscription
from apps.notifications.services import notify

from .conftest import client_for

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]
SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "BPk3", "auth": "a1"}}


def key_pair():
    """A real P-256 pair (generated per test run, never stored): readiness checks that the keys belong together."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    k = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    return (b64(k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
            b64(k.private_numbers().private_value.to_bytes(32, "big")))


@pytest.fixture
def keys(settings):
    settings.VAPID_PUBLIC_KEY, settings.VAPID_PRIVATE_KEY = key_pair()


class FakePush:
    def __init__(self, monkeypatch, fail_status=None):
        self.sent = []
        import pywebpush

        def webpush(subscription_info, data, **kw):
            if fail_status:
                raise pywebpush.WebPushException("gone", response=type("R", (), {"status_code": fail_status})())
            self.sent.append((subscription_info["endpoint"], json.loads(data)))

        monkeypatch.setattr(pywebpush, "webpush", webpush)


def test_push_is_off_without_keys(world, settings):
    settings.VAPID_PUBLIC_KEY = settings.VAPID_PRIVATE_KEY = ""
    c = client_for(world.s1)
    assert c.get("/api/v1/push/config").json() == {"enabled": False, "status": "not_configured", "public_key": None, "this_device": False,
                                                   "this_device_inactive": False, "devices": 0}
    r = c.post("/api/v1/push/subscriptions", SUB, format="json")
    assert r.status_code == 503 and r.json()["code"] == "push_not_configured"
    assert client_for(world.admin).get("/api/ready").json()["features"]["push"] == "not_configured"


def test_subscribe_receive_generic_text_and_opt_out(world, keys, monkeypatch):
    fake = FakePush(monkeypatch)
    c = client_for(world.s1)
    assert c.post("/api/v1/push/subscriptions", SUB, format="json").status_code == 201
    assert c.get("/api/v1/push/config", {"endpoint": SUB["endpoint"]}).json()["this_device"] is True
    notify(world.s1, "feedback_new", "تقييم جديد من الأستاذ فلان", "سورة الملك 1–10: 4 من 5", link="/tasks/7", dedupe="t1")
    [(ep, payload)] = fake.sent
    n = Notification.objects.get(recipient=world.s1, kind="feedback_new")
    assert ep == SUB["endpoint"] and payload["body"] == "وصل تقييم جديد من معلمك." and payload["url"] == f"/#/n/{n.pk}"
    assert "الملك" not in json.dumps(payload, ensure_ascii=False) and "فلان" not in json.dumps(payload, ensure_ascii=False)
    notify(world.s2, "feedback_new", "x", dedupe="t2")  # other users' devices are not touched
    assert len(fake.sent) == 1
    assert c.delete("/api/v1/push/subscriptions", {"endpoint": SUB["endpoint"]}, format="json").json() == {"removed": 1, "shared": False}
    notify(world.s1, "assignment_new", "x", dedupe="t3")
    assert len(fake.sent) == 1  # opted out


@pytest.mark.parametrize("status,kept", [(410, False), (404, False), (500, True)])
def test_gone_endpoints_are_removed_others_kept(world, keys, monkeypatch, status, kept):
    FakePush(monkeypatch, fail_status=status)
    client_for(world.s1).post("/api/v1/push/subscriptions", SUB, format="json")
    assert notify(world.s1, "review_due", "x", dedupe="r") is not None  # the in-app notification is unaffected
    assert PushSubscription.objects.filter(endpoint=SUB["endpoint"]).exists() is kept


def test_invalid_subscriptions_refused_and_shared_device_moves(world, keys):
    c = client_for(world.s1)
    for bad in ({"endpoint": "http://insecure/x", "keys": SUB["keys"]}, {"endpoint": SUB["endpoint"], "keys": {}}, {}):
        assert c.post("/api/v1/push/subscriptions", bad, format="json").status_code == 400
    c.post("/api/v1/push/subscriptions", SUB, format="json")
    client_for(world.s2).post("/api/v1/push/subscriptions", SUB, format="json")  # same browser, another account signs in
    assert PushSubscription.objects.get(endpoint=SUB["endpoint"]).user_id == world.s2.id
    assert client_for(world.s1).delete("/api/v1/push/subscriptions", SUB, format="json").json() == {"removed": 0, "shared": False}


def test_preferences_mute_a_category_but_never_account_notices(world, keys, monkeypatch):
    fake = FakePush(monkeypatch)
    c = client_for(world.s1)
    c.post("/api/v1/push/subscriptions", SUB, format="json")
    r = c.patch("/api/v1/me", {"notify_prefs": {"tasks": False}}, format="json")
    assert r.status_code == 200 and r.json()["notify_prefs"] == {"tasks": False}
    assert c.patch("/api/v1/me", {"notify_prefs": {"tasks": "no"}}, format="json").status_code == 400
    assert c.patch("/api/v1/me", {"notify_prefs": {"grades": False}}, format="json").status_code == 400
    c.patch("/api/v1/me", {"notify_prefs": {"news": False}}, format="json")  # merged, tasks stays off
    world.s1.refresh_from_db()
    assert world.s1.notify_prefs == {"tasks": False, "news": False}
    from apps.notifications.models import Notification

    notify(world.s1, "assignment_new", "x", dedupe="p1")  # muted: kept in the app, not pushed
    assert fake.sent == [] and Notification.objects.filter(recipient=world.s1, kind="assignment_new").exists()
    notify(world.s1, "session_reminder", "x", dedupe="p2")
    notify(world.s1, "absence_warning", "x", dedupe="p3")  # account notice: always pushed
    assert [p["body"] for _, p in fake.sent] == ["تذكير بجلسة قادمة.", "تنبيه بشأن الحضور."]


def test_every_kind_in_use_has_generic_text_and_no_private_details(world, keys, monkeypatch):
    import re
    from pathlib import Path

    from apps.notifications.push import FALLBACK, payload_for

    root = Path(__file__).resolve().parents[1] / "apps"
    kinds = set()
    for f in root.rglob("*.py"):
        kinds |= set(re.findall(r'(?:notify|after_commit|_tell)\([\w.]+,\s*"([a-z_]+)"', f.read_text(encoding="utf-8")))
    kinds |= {"series_paused", "series_active", "series_cancelled"}   # series.set_status: f"series_{new}"
    assert {"waitlist_offer", "makeup_granted", "excuse_approved", "weekly_report"} <= kinds
    for k in kinds:
        p = payload_for(k, "/x")
        assert set(p) == {"title", "body", "url", "tag"}, k
        assert p["body"] != FALLBACK[1], f"{k} has no specific generic text"


def test_logout_removes_this_devices_subscription(world, keys):
    c = client_for(world.s1)
    c.post("/api/v1/push/subscriptions", SUB, format="json")
    other = {**SUB, "endpoint": "https://fcm.googleapis.com/fcm/send/other"}
    c.post("/api/v1/push/subscriptions", other, format="json")
    assert c.post("/api/v1/auth/logout", {"push_endpoint": SUB["endpoint"]}, format="json").status_code == 204
    assert list(PushSubscription.objects.values_list("endpoint", flat=True)) == [other["endpoint"]]


def test_sent_as_high_urgency_so_idle_android_phones_show_it(world, keys, monkeypatch):
    """Without `Urgency: high` FCM treats the push as normal priority and an idle (Doze) Android phone may never show it."""
    import pywebpush

    from apps.notifications.models import PushSubscription
    from apps.notifications.services import notify

    seen = []
    monkeypatch.setattr(pywebpush, "webpush", lambda subscription_info, data, **kw: seen.append(kw))
    PushSubscription.objects.create(user=world.s1, endpoint="https://fcm.googleapis.com/fcm/send/u1", p256dh="p", auth="a", device="Android")
    notify(world.s1, "assignment_new", "x", "y", dedupe="urgency")
    assert seen and seen[0]["headers"]["Urgency"] == "high" and seen[0]["ttl"] == 6 * 3600


def test_real_request_carries_the_urgency_header(world, keys, monkeypatch):
    """Through the real pywebpush encoder (only the HTTP call is replaced): the header reaches the push service."""
    import base64

    import requests
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from apps.notifications import push
    from apps.notifications.models import PushSubscription

    k = ec.generate_private_key(ec.SECP256R1())
    p256dh = base64.urlsafe_b64encode(k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
    sub = PushSubscription.objects.create(user=world.s1, endpoint="https://fcm.googleapis.com/fcm/send/u2", p256dh=p256dh,
                                          auth=base64.urlsafe_b64encode(b"0123456789abcdef").rstrip(b"=").decode(), device="Android")
    sent = {}

    def post(url, data=None, headers=None, timeout=None, **kw):
        sent.update(headers or {})
        return type("R", (), {"status_code": 201, "text": "", "headers": {}})()

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests.Session, "post", lambda self, *a, **kw: post(*a, **kw))
    ok, _ = push.send_one(sub, push.TEST, kind="test")
    h = {k.lower(): str(v) for k, v in sent.items()}
    assert ok and h.get("urgency") == "high" and h.get("ttl") == str(6 * 3600)


# ---- M4: only real push services, a few devices per account ------------------------------------------------------------
@pytest.mark.parametrize("ep", ["https://fcm.googleapis.com/fcm/send/x1", "https://updates.push.services.mozilla.com/wpush/v2/x1",
                                "https://web.push.apple.com/QOx1", "https://wns2-par02p.notify.windows.com/w/?token=x1"])
def test_major_push_services_are_accepted(world, keys, ep):
    assert client_for(world.s1).post("/api/v1/push/subscriptions", {**SUB, "endpoint": ep}, format="json").status_code == 201


@pytest.mark.parametrize("ep", ["https://evil.example/x", "https://fcm.googleapis.com.evil.example/x", "https://evil.example/fcm.googleapis.com/x",
                                "https://fcm.googleapis.com:8443/x", "https://push.services.mozilla.com.evil.example/x", "https://169.254.169.254/x",
                                "https://notify.windows.com.evil.example/x"])
def test_other_hosts_are_refused_with_a_clear_400(world, keys, ep):
    r = client_for(world.s1).post("/api/v1/push/subscriptions", {**SUB, "endpoint": ep}, format="json")
    assert r.status_code == 400 and r.json()["code"] == "push_service_not_allowed"
    assert "خدمة الإشعارات" in r.json()["message"]
    assert not PushSubscription.objects.filter(endpoint=ep).exists()


def test_allowed_hosts_are_configurable(world, keys, settings):
    settings.PUSH_ALLOWED_HOSTS = ["push.example.test", "*.push.example.org"]
    c = client_for(world.s1)
    assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": "https://push.example.test/a"}, format="json").status_code == 201
    assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": "https://eu.push.example.org/a"}, format="json").status_code == 201
    assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": "https://push.example.org/a"}, format="json").status_code == 400
    assert c.post("/api/v1/push/subscriptions", SUB, format="json").status_code == 400          # FCM no longer listed


def test_a_new_device_over_the_cap_replaces_the_least_recently_used(world, keys, settings):
    """M4: at PUSH_MAX_DEVICES_PER_USER active devices, a new one is accepted and the device used longest ago (last
    successful push, else when it was registered) is switched off."""
    from datetime import timedelta

    from django.utils import timezone

    settings.PUSH_MAX_DEVICES_PER_USER = 3
    c = client_for(world.s1)
    eps = [f"https://fcm.googleapis.com/fcm/send/d{i}" for i in range(5)]
    for ep in eps[:3]:
        assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": ep}, format="json").status_code == 201
    now = timezone.now()
    PushSubscription.objects.filter(endpoint=eps[0]).update(last_success_at=now - timedelta(minutes=1))   # used just now
    PushSubscription.objects.filter(endpoint=eps[1]).update(last_success_at=now - timedelta(days=30))     # used long ago
    PushSubscription.objects.filter(endpoint=eps[2]).update(created_at=now - timedelta(days=2))           # never used, newer
    r = c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": eps[3]}, format="json")
    assert r.status_code == 201
    active = set(PushSubscription.objects.filter(user=world.s1, active=True).values_list("endpoint", flat=True))
    assert active == {eps[0], eps[2], eps[3]}                                       # d1 (oldest use) switched off, not deleted
    assert PushSubscription.objects.filter(endpoint=eps[1], active=False).exists()
    PushSubscription.objects.filter(endpoint=eps[2]).update(created_at=now - timedelta(days=60))          # now the oldest
    assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": eps[4]}, format="json").status_code == 201
    assert set(PushSubscription.objects.filter(user=world.s1, active=True).values_list("endpoint", flat=True)) == {eps[0], eps[3], eps[4]}
    assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": eps[0]}, format="json").status_code == 201   # re-registering
    assert PushSubscription.objects.filter(user=world.s1, active=True).count() == 3                       # switches nothing off
    assert client_for(world.s2).post("/api/v1/push/subscriptions", {**SUB, "endpoint": "https://fcm.googleapis.com/fcm/send/s2"},
                                     format="json").status_code == 201                                     # per account


def test_rotation_to_a_host_outside_the_allowlist_changes_nothing(world, keys):
    """M4: /push/rotate (no session) obeys the same host allowlist as a new registration."""
    from rest_framework.test import APIClient

    assert client_for(world.s1).post("/api/v1/push/subscriptions", SUB, format="json").status_code == 201
    before = PushSubscription.objects.values("endpoint", "p256dh", "auth", "active").get(user=world.s1)
    anon = APIClient()
    for ep in ("https://attacker.example/hook", "https://fcm.googleapis.com:8443/fcm/send/x", "http://fcm.googleapis.com/fcm/send/x",
               "https://googleapis.com/x", "https://evil.fcm.googleapis.com.attacker.example/x"):
        r = anon.post("/api/v1/push/rotate", {"old": SUB, "new": {"endpoint": ep, "keys": {"p256dh": "NEW", "auth": "n1"}}}, format="json")
        assert r.status_code == 204
        assert PushSubscription.objects.values("endpoint", "p256dh", "auth", "active").get(user=world.s1) == before, ep
    good = "https://fcm.googleapis.com/fcm/send/rotated"                                      # an allowed host still rotates
    anon.post("/api/v1/push/rotate", {"old": SUB, "new": {"endpoint": good, "keys": {"p256dh": "NEW", "auth": "n1"}}}, format="json")
    assert PushSubscription.objects.get(user=world.s1).endpoint == good


def test_rotating_a_replaced_device_does_not_go_over_the_cap(world, keys, settings):
    """M4: a device the cap switched off ("replaced") stays off when its browser rotates the subscription."""
    from rest_framework.test import APIClient

    settings.PUSH_MAX_DEVICES_PER_USER = 2
    c = client_for(world.s1)
    eps = [f"https://fcm.googleapis.com/fcm/send/c{i}" for i in range(3)]
    for ep in eps:
        assert c.post("/api/v1/push/subscriptions", {**SUB, "endpoint": ep}, format="json").status_code == 201
    old = PushSubscription.objects.get(endpoint=eps[0])
    assert not old.active and old.last_failure == "replaced"
    new = "https://fcm.googleapis.com/fcm/send/c0-rotated"
    r = APIClient().post("/api/v1/push/rotate", {"old": {**SUB, "endpoint": eps[0]},
                                                 "new": {"endpoint": new, "keys": {"p256dh": "NEW", "auth": "n1"}}}, format="json")
    assert r.status_code == 204
    old.refresh_from_db()
    assert old.endpoint == new and not old.active and old.last_failure == "replaced"            # keys follow, still off
    assert PushSubscription.objects.filter(user=world.s1, active=True).count() == 2
