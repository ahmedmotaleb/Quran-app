"""Unified «الحلقات» (owner request 3 Dec 2026): admins create, reschedule and edit sessions; «السجل»; the week rows
carry each student's excuse status. Existing data is never changed by reading."""
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import AdminProfile, Role
from apps.notifications.models import Notification
from apps.scheduling.models import Booking, BookingExcuse, SessionOccurrence

from .conftest import client_for, make_user

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]


def staff(email, perms):
    from apps.accounts import totp

    u = make_user(email, Role.ADMIN, is_staff=True, owner=False)
    AdminProfile.objects.create(user=u, access_level="admin", preset="custom", permissions=perms)
    u.mfa_secret, u.mfa_enabled = totp.new_secret(), True
    u.save()
    return u


def at(hours):
    return (timezone.now() + timedelta(hours=hours)).replace(second=0, microsecond=0)


def body(world, **kw):
    return {"teacher": world.t1.pk, "students": [world.s1.pk, world.s2.pk], "starts_at": at(24).isoformat(), "minutes": 45,
            "title": "حلقة الإدارة", "request_id": "req-000001", **kw}


def test_admin_creates_a_group_session_for_any_students_once(world):
    c = client_for(world.admin)
    r = c.post("/api/v1/admin/sessions", body(world), format="json")
    assert r.status_code == 201, r.json()
    d = r.json()
    assert d["kind"] == "group" and {s["id"] for s in d["students"]} == {world.s1.pk, world.s2.pk} and d["teacher"]["id"] == world.t1.pk
    again = c.post("/api/v1/admin/sessions", body(world), format="json")                       # double tap: same session
    assert again.status_code == 200 and again.json()["id"] == d["id"]
    assert SessionOccurrence.objects.filter(teacher=world.t1).count() == 1
    assert Notification.objects.filter(recipient=world.s1, kind="booking_created").exists()
    assert Notification.objects.filter(recipient=world.t1, kind="session_created_by_admin").exists()


def test_create_validation_overlap_and_permissions(world):
    c = client_for(world.admin)
    assert c.post("/api/v1/admin/sessions", body(world, starts_at=at(-1).isoformat(), request_id="req-past1"), format="json").status_code == 400
    assert c.post("/api/v1/admin/sessions", body(world, kind="individual", request_id="req-kind1"), format="json").status_code == 400
    assert c.post("/api/v1/admin/sessions", body(world, teacher=world.s1.pk, request_id="req-teach"), format="json").status_code == 400
    assert c.post("/api/v1/admin/sessions", body(world, request_id="req-first"), format="json").status_code == 201
    r = c.post("/api/v1/admin/sessions", body(world, students=[world.s2.pk], request_id="req-overl"), format="json")
    assert r.status_code == 409
    viewer = staff("v@x.test", ["sessions.view"])
    assert client_for(viewer).post("/api/v1/admin/sessions", body(world, request_id="req-viewr"), format="json").status_code == 403
    assert client_for(world.t1).post("/api/v1/admin/sessions", body(world, request_id="req-teacr"), format="json").status_code == 403


def test_admin_reschedules_and_sets_the_link_participants_told(world):
    c = client_for(world.admin)
    o = c.post("/api/v1/admin/sessions", body(world, students=[world.s1.pk]), format="json").json()
    new = at(48)
    r = c.patch(f"/api/v1/admin/sessions/{o['id']}", {"starts_at": new.isoformat(), "minutes": 60, "meeting_url": "https://meet.google.com/abc-defg-hij"},
                format="json")
    assert r.status_code == 200, r.json()
    occ = SessionOccurrence.objects.get(pk=o["id"])
    assert occ.starts_at == new and occ.ends_at == new + timedelta(minutes=60) and occ.meeting_url.startswith("https://meet.google.com/")
    assert Notification.objects.filter(recipient=world.s1, kind="session_rescheduled").count() == 1
    assert Notification.objects.filter(recipient=world.t1, kind="session_rescheduled").count() == 1
    assert Booking.objects.get(occurrence=occ, student=world.s1).status == "confirmed"                 # the booking is kept
    assert c.patch(f"/api/v1/admin/sessions/{o['id']}", {"meeting_url": "not a link"}, format="json").status_code == 400
    assert c.patch(f"/api/v1/admin/sessions/{o['id']}", {"starts_at": at(-3).isoformat()}, format="json").status_code == 400
    assert c.patch(f"/api/v1/admin/sessions/{o['id']}", {}, format="json").status_code == 400


def test_a_started_session_keeps_its_time_but_its_link_can_change(world):
    now = timezone.now()
    o = SessionOccurrence.objects.create(teacher=world.t1, starts_at=now - timedelta(minutes=5), ends_at=now + timedelta(minutes=40), capacity=1)
    c = client_for(world.admin)
    assert c.patch(f"/api/v1/admin/sessions/{o.pk}", {"starts_at": at(5).isoformat()}, format="json").status_code == 409
    assert c.patch(f"/api/v1/admin/sessions/{o.pk}", {"meeting_url": "https://zoom.us/j/123456789"}, format="json").status_code == 200


def test_log_lists_scheduling_changes_without_private_excuse_reasons(world):
    c = client_for(world.admin)
    o = c.post("/api/v1/admin/sessions", body(world, students=[world.s1.pk]), format="json").json()
    c.patch(f"/api/v1/admin/sessions/{o['id']}", {"title": "تعديل"}, format="json")
    from apps.core.audit import audit

    audit("excuse.created", actor=world.s1, reason="مريض جدًا")
    audit("auth.login", actor=world.s1)
    rows = c.get("/api/v1/admin/circles/log").json()["results"]
    actions = [r["action"] for r in rows]
    assert "session.created_by_admin" in actions and "session.edited_by_admin" in actions and "auth.login" not in actions
    ex = next(r for r in rows if r["action"] == "excuse.created")
    assert "reason" not in ex["data"]
    assert client_for(staff("nos@x.test", ["users.view"])).get("/api/v1/admin/circles/log").status_code == 403


def test_week_rows_show_excuse_status(world):
    now = timezone.now()
    o = SessionOccurrence.objects.create(teacher=world.t1, starts_at=now - timedelta(hours=3), ends_at=now - timedelta(hours=2), capacity=1)
    b = Booking.objects.create(occurrence=o, student=world.s1, idempotency_key="ex-1", attendance="excused")
    BookingExcuse.objects.create(booking=b, student=world.s1, reason="سفر", status="approved")
    d = client_for(world.admin).get("/api/v1/admin/sessions/week").json()
    row = next(x for x in d["results"] if x["id"] == o.pk)
    assert row["students"][0]["excuse"] == "approved" and "سفر" not in str(row)
