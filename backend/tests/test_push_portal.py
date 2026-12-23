"""One phone, two portals (owner report 23 Dec 2026): opening the learners' app with another account on the owner's
phone took the phone's push registration away from the admin account, so administration notices stopped arriving.
Now the app and the admin portal each keep their own registration of the browser's one subscription."""
import pytest

from apps.notifications.models import PushSubscription
from apps.notifications.services import notify

from .conftest import client_for
from .test_push_devices import ANDROID, Recorder, keys, sub  # noqa: F401 — `keys` is a fixture

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]
ADMIN = {"HTTP_X_HALQA_PORTAL": "admin"}


def register(user, n, portal=False):
    return client_for(user).post("/api/v1/push/subscriptions", sub(n), format="json", HTTP_USER_AGENT=ANDROID, **(ADMIN if portal else {}))


def test_the_app_no_longer_takes_the_phone_from_the_admin_account(world, keys, monkeypatch):
    fake = Recorder(monkeypatch)
    assert register(world.admin, 1, portal=True).status_code == 201
    assert register(world.s1, 1).status_code == 201                       # the same phone, the app, a student account
    rows = {r.portal: r.user_id for r in PushSubscription.objects.filter(endpoint=sub(1)["endpoint"])}
    assert rows == {"admin": world.admin.pk, "app": world.s1.pk}
    notify(world.admin, "admin_activity_registration", "تسجيل مستخدم جديد", dedupe="r1", data={"admin_section": "activity"})
    notify(world.s1, "assignment_new", "x", dedupe="a1")
    assert [ep for ep, _ in fake.sent] == [sub(1)["endpoint"], sub(1)["endpoint"]]   # both reached the phone
    assert fake.sent[0][1]["url"] == "/admin/#/admin/activity"


def test_within_one_portal_the_phone_still_moves_to_the_new_account(world, keys):
    register(world.s1, 1)
    register(world.s2, 1)                                                 # a shared phone, app sign-in as someone else
    assert list(PushSubscription.objects.filter(endpoint=sub(1)["endpoint"]).values_list("user_id", "portal")) == [(world.s2.pk, "app")]


def test_one_account_registered_in_both_portals_gets_each_notice_once(world, keys, monkeypatch):
    fake = Recorder(monkeypatch)
    register(world.t1, 1)
    register(world.t1, 1, portal=True)                                    # a teacher with admin access, same phone
    assert PushSubscription.objects.filter(user=world.t1).count() == 2
    notify(world.t1, "booking_confirmed", "x", dedupe="b1")
    assert len(fake.sent) == 1


def test_turning_off_or_signing_out_in_one_portal_keeps_the_other(world, keys):
    register(world.admin, 1, portal=True)
    register(world.s1, 1)
    r = client_for(world.s1).delete("/api/v1/push/subscriptions", {"endpoint": sub(1)["endpoint"]}, format="json")
    assert r.json() == {"removed": 1, "shared": True}                     # the app must keep the browser subscribed
    assert list(PushSubscription.objects.values_list("portal", flat=True)) == ["admin"]
    register(world.s1, 1)
    client_for(world.s1).post("/api/v1/auth/logout", {"push_endpoint": sub(1)["endpoint"]}, format="json")
    assert list(PushSubscription.objects.values_list("portal", flat=True)) == ["admin"]
    r = client_for(world.admin).delete("/api/v1/push/subscriptions", {"endpoint": sub(1)["endpoint"]}, format="json", **ADMIN)
    assert r.json() == {"removed": 1, "shared": False} and not PushSubscription.objects.exists()


def test_a_rotated_subscription_moves_for_both_portals(world, keys):
    register(world.admin, 1, portal=True)
    register(world.s1, 1)
    r = client_for(world.s1).post("/api/v1/push/rotate", {"old": sub(1), "new": sub(9)}, format="json")
    assert r.status_code == 204
    assert sorted(PushSubscription.objects.values_list("portal", "endpoint")) == [("admin", sub(9)["endpoint"]), ("app", sub(9)["endpoint"])]


def test_existing_admin_registrations_are_marked_admin(world):
    from importlib import import_module

    from django.apps import apps

    PushSubscription.objects.create(user=world.admin, endpoint=sub(1)["endpoint"], p256dh="k", auth="a")
    PushSubscription.objects.create(user=world.s1, endpoint=sub(2)["endpoint"], p256dh="k", auth="a")
    import_module("apps.notifications.migrations.0009_push_portal").mark_admin_rows(apps, None)
    assert dict(PushSubscription.objects.values_list("user_id", "portal")) == {world.admin.pk: "admin", world.s1.pk: "app"}
