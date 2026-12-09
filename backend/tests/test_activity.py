"""«نشاط المستخدمين», owner notices and the weekly report (owner request 3 Dec 2026)."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.accounts.models import AdminProfile, Role
from apps.core import activity, owner_alerts
from apps.core.models import ActivityEvent, AppSettings, OwnerAlertPref, WeeklyReport
from apps.notifications.models import Notification
from apps.scheduling.models import Booking, SessionOccurrence

from .conftest import PW, client_for, make_user

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("commit_now")]
CAIRO = ZoneInfo("Africa/Cairo")
K = ActivityEvent.Kind


def sess(teacher, start, minutes=45, students=(), att=None, **kw):
    o = SessionOccurrence.objects.create(teacher=teacher, starts_at=start, ends_at=start + timedelta(minutes=minutes),
                                         capacity=max(1, len(students)), kind="group" if len(students) > 1 else "individual", **kw)
    for s in students:
        Booking.objects.create(occurrence=o, student=s, idempotency_key=f"a-{o.pk}-{s.pk}", attendance=(att or {}).get(s.pk, ""))
    return o


def limited_admin(email, perms):
    from apps.accounts import totp

    u = make_user(email, Role.ADMIN, is_staff=True, owner=False)
    AdminProfile.objects.create(user=u, access_level="admin", preset="custom", permissions=perms)
    u.mfa_secret, u.mfa_enabled = totp.new_secret(), True
    u.save()
    return u


def settings_set(**kw):
    s = AppSettings.load()
    for k, v in kw.items():
        setattr(s, k, v)
    s.save()


# ---- recording -----------------------------------------------------------------------------------------------------
def test_one_record_per_person_kind_day_and_reference(world):
    assert activity.record(world.s1, K.ACTIVE) is True
    assert activity.record(world.s1, K.ACTIVE) is False                       # same day: nothing new
    assert activity.record(world.s1, K.SESSION_JOINED, "occ:1") and activity.record(world.s1, K.SESSION_JOINED, "occ:2")
    assert not activity.record(world.s1, K.SESSION_JOINED, "occ:1")
    assert activity.record(world.s1, K.ACTIVE, at=timezone.now() + timedelta(days=1))   # the next Cairo day counts again
    assert ActivityEvent.objects.filter(user=world.s1).count() == 4
    assert activity.record(world.admin, K.LOGIN) is False                    # administrators are not counted
    world.s1.refresh_from_db()
    assert world.s1.last_active_at is not None


def test_cairo_day_boundary_follows_cairo_not_utc():
    # 22:30 UTC on 30 Oct 2026 is 01:30 on 31 Oct in Cairo (winter time, UTC+2) — a different Cairo day.
    assert activity.cairo_day(datetime(2026, 10, 30, 22, 30, tzinfo=ZoneInfo("UTC"))) == date(2026, 10, 31)
    # In summer (UTC+3) 21:30 UTC is already the next day.
    assert activity.cairo_day(datetime(2026, 7, 10, 21, 30, tzinfo=ZoneInfo("UTC"))) == date(2026, 7, 11)


def test_sign_in_and_registration_are_recorded_and_the_owner_told(world, client):
    r = client.post("/api/v1/auth/login", {"identifier": "s1@x.test", "password": PW, "client": "native"}, format="json")
    assert r.status_code == 200, r.json()
    assert ActivityEvent.objects.filter(user=world.s1, kind=K.LOGIN).count() == 1
    client.post("/api/v1/auth/login", {"identifier": "s1@x.test", "password": PW, "client": "native"}, format="json")
    assert ActivityEvent.objects.filter(user=world.s1, kind=K.LOGIN).count() == 1   # deduplicated
    settings_set(open_signup=True)
    r = client.post("/api/v1/auth/register", {"email": "new@x.test", "password": "Very-long-pass-123", "full_name": "طالب جديد",
                                              "timezone": "Africa/Cairo", "gender": "male", "client": "native"}, format="json")
    assert r.status_code == 201, r.json()
    assert ActivityEvent.objects.filter(user__email="new@x.test", kind=K.REGISTERED).exists()
    n = Notification.objects.filter(recipient=world.admin, kind="admin_activity_registration")
    assert n.count() == 1 and "طالب جديد" in n.first().body and n.first().data["admin_section"] == "activity"
    assert "password" not in n.first().body.lower()


def test_heartbeat_counts_foreground_use_only_every_five_minutes(world):
    c = client_for(world.s1)
    assert c.post("/api/v1/me/activity").status_code == 204
    assert c.post("/api/v1/me/activity").status_code == 204
    assert ActivityEvent.objects.filter(user=world.s1, kind=K.ACTIVE).count() == 1
    # Background polls never record activity.
    c.get("/api/v1/notifications/unread")
    assert ActivityEvent.objects.filter(user=world.s1).count() == 1
    assert client_for(world.admin).post("/api/v1/me/activity").status_code == 204
    assert not ActivityEvent.objects.filter(user=world.admin).exists()


def test_join_attendance_recitation_cancel_hooks(world):
    now = timezone.now()
    o = sess(world.t1, now - timedelta(minutes=5), 45, [world.s1, world.s2], meeting_url="https://meet.google.com/abc-defg-hij")
    assert client_for(world.s1).post(f"/api/v1/bookings/{o.bookings.get(student=world.s1).pk}/join").status_code == 200
    assert ActivityEvent.objects.filter(user=world.s1, kind=K.SESSION_JOINED, ref=f"occ:{o.pk}").exists()
    assert client_for(world.t1).post(f"/api/v1/teacher/occurrences/{o.pk}/joined").status_code == 204
    assert ActivityEvent.objects.filter(user=world.t1, kind=K.SESSION_JOINED, ref=f"occ:{o.pk}").exists()
    b2 = o.bookings.get(student=world.s2)
    r = client_for(world.t1).post(f"/api/v1/bookings/{b2.pk}/attendance", {"attendance": "absent"}, format="json")
    assert r.status_code in (200, 204), r.content
    assert ActivityEvent.objects.filter(user=world.t1, kind=K.ATTENDANCE).exists()
    # Defaults: «غياب طالب» is in the daily digest, not immediate; «بدء جلسة» is off.
    assert not Notification.objects.filter(recipient=world.admin, kind__startswith="admin_activity_student_absent").exists()
    assert not Notification.objects.filter(recipient=world.admin, kind="admin_activity_session_started").exists()
    later = sess(world.t2, now + timedelta(days=2), 45, [world.s2])
    r = client_for(world.admin).post(f"/api/v1/admin/sessions/{later.pk}/cancel", {"reason": "ظرف طارئ"}, format="json")
    assert r.status_code in (200, 204), r.content
    assert not ActivityEvent.objects.filter(user=world.admin).exists()         # administrators are not counted


def test_immediate_notice_once_per_event(world):
    OwnerAlertPref.objects.create(admin=world.admin, event="session_started", mode="immediate")
    o = sess(world.t1, timezone.now() - timedelta(minutes=2), 45, [world.s1])
    activity.session_joined(world.s1, o)
    activity.session_joined(world.t1, o)
    owner_alerts.emit("session_started", "بدأت جلسة", ref=f"occ:{o.pk}")       # a retry: still one
    assert Notification.objects.filter(recipient=world.admin, kind="admin_activity_session_started").count() == 1


# ---- permissions ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/api/v1/admin/activity/summary", "/api/v1/admin/activity/users", "/api/v1/admin/activity/alerts",
                                  "/api/v1/admin/activity/reports"])
def test_only_owners_or_admins_with_activity_view(world, path):
    assert client_for(world.admin).get(path).status_code == 200
    other = limited_admin("ops@x.test", ["sessions.view", "users.view"])
    assert client_for(other).get(path).status_code == 403
    assert client_for(world.t1).get(path).status_code == 403
    assert client_for(world.s1).get(path).status_code == 403
    granted = limited_admin("viewer@x.test", ["activity.view"])
    assert client_for(granted).get(path).status_code == 200


def test_user_activity_needs_the_permission_and_shows_no_secrets(world):
    activity.record(world.s1, K.LOGIN)
    other = limited_admin("ops2@x.test", ["users.view"])
    assert client_for(other).get(f"/api/v1/admin/activity/users/{world.s1.pk}").status_code == 403
    d = client_for(world.admin).get(f"/api/v1/admin/activity/users/{world.s1.pk}").json()
    assert d["user"]["id"] == world.s1.pk and d["active_days_30"] == 1 and d["recent"][0]["kind"] == "login"
    blob = str(d).lower()
    assert "password" not in blob and "token" not in blob
    assert client_for(world.admin).get(f"/api/v1/admin/activity/users/{world.admin.pk}").status_code == 404


def test_csv_export_needs_exports_permission(world):
    activity.record(world.s1, K.ACTIVE)
    viewer = limited_admin("v2@x.test", ["activity.view"])
    assert client_for(viewer).get("/api/v1/admin/activity/users", {"export": "csv"}).status_code == 403
    r = client_for(world.admin).get("/api/v1/admin/activity/users", {"export": "csv"})
    assert r.status_code == 200 and r["Content-Type"].startswith("text/csv")
    body = r.content.decode("utf-8-sig")
    assert body.splitlines()[0].startswith("الاسم,الدور") and "s1" in body


# ---- analytics -----------------------------------------------------------------------------------------------------
def test_unique_active_users_and_roles(world):
    now = timezone.now()
    for u in (world.s1, world.s2, world.t1):
        activity.record(u, K.ACTIVE, at=now)
    activity.record(world.s1, K.LOGIN, at=now)                                # same person, another kind: still one
    activity.record(world.s2, K.ACTIVE, at=now - timedelta(days=10))
    d = client_for(world.admin).get("/api/v1/admin/activity/summary").json()
    assert d["dau"] == {"total": 3, "student": 2, "teacher": 1, "parent": 0}
    assert d["mau"]["total"] == 3 and d["wau"]["total"] == 3
    assert d["inactive"] == 2                                                 # t2 and p1: no activity in 30 days


def test_session_figures_never_complete_by_time_alone(world):
    now = timezone.now()
    today = activity.cairo_day(now)
    base = datetime.combine(today - timedelta(days=1), time(10), CAIRO)
    held = sess(world.t1, base, 60, [world.s1], {world.s1.pk: "present"})
    sess(world.t1, base + timedelta(hours=2), 45, [world.s2], {world.s2.pk: "absent"})
    unmarked = sess(world.t2, base + timedelta(hours=4), 45, [world.s1])                     # ended, nothing recorded
    sess(world.t2, base + timedelta(hours=6), 45, [world.s2], status="cancelled")
    st = activity.session_stats(datetime.combine(today - timedelta(days=1), time(0), CAIRO), datetime.combine(today, time(0), CAIRO), now)
    assert (st["scheduled"], st["completed"], st["missed"], st["unconfirmed"], st["cancelled"]) == (3, 1, 1, 1, 1)
    assert st["teaching_minutes_estimated"] == 60                                            # only the held session
    assert st["attendance_rate"] == 0.5 and st["started"] == 1
    t2 = next(t for t in st["teachers"] if t["id"] == world.t2.pk)
    assert t2["completed"] == 0 and t2["unconfirmed"] == 1 and t2["cancelled"] == 1
    # The teacher joined from HALQA: «بدأت» but still not «انعقدت» until attendance is recorded.
    activity.session_joined(world.t2, unmarked)
    st = activity.session_stats(datetime.combine(today - timedelta(days=1), time(0), CAIRO), datetime.combine(today, time(0), CAIRO), now)
    assert st["started"] == 2 and st["completed"] == 1
    assert held.pk


def test_weekly_counts_per_person(world):
    now = timezone.now()
    sat = activity.cairo_day(now) - timedelta(days=(activity.cairo_day(now).weekday() - 5) % 7) - timedelta(days=7)   # last week
    for d in range(3):
        sess(world.t1, datetime.combine(sat + timedelta(days=d), time(17), CAIRO), 30, [world.s1], {world.s1.pk: "present" if d else "absent"})
    r = client_for(world.admin).get("/api/v1/admin/activity/users", {"from": sat.isoformat(), "to": (sat + timedelta(days=6)).isoformat(), "role": "student"})
    rows = {x["id"]: x for x in r.json()["results"]}
    assert (rows[world.s1.pk]["sessions"], rows[world.s1.pk]["completed"], rows[world.s1.pk]["missed"]) == (3, 2, 1)
    assert world.t1.pk not in rows
    r = client_for(world.admin).get("/api/v1/admin/activity/users", {"from": sat.isoformat(), "to": (sat + timedelta(days=6)).isoformat(), "q": "t1"})
    t = r.json()["results"][0]
    assert t["id"] == world.t1.pk and (t["sessions"], t["completed"], t["missed"]) == (3, 2, 1)
    assert client_for(world.admin).get("/api/v1/admin/activity/users", {"from": "2026-01-10", "to": "2026-01-01"}).status_code == 400


def test_trends_are_weekly_and_monthly(world):
    d = client_for(world.admin).get("/api/v1/admin/activity/summary", {"trends": "1"}).json()
    assert len(d["trends"]["weeks"]) == 12 and len(d["trends"]["months"]) == 6
    assert date.fromisoformat(d["trends"]["weeks"][-1]["week_start"]).weekday() == 5


# ---- owner notices, digests, weekly report -------------------------------------------------------------------------
def test_alert_preferences_are_per_admin_and_validated(world):
    c = client_for(world.admin)
    d = c.get("/api/v1/admin/activity/alerts").json()
    modes = {e["event"]: e["mode"] for e in d["events"]}
    assert modes["first_activity"] == "off" and modes["session_started"] == "off" and modes["weekly_report"] == "immediate"
    assert c.put("/api/v1/admin/activity/alerts", {"modes": {"first_activity": "immediate"}}, format="json").status_code == 200
    assert c.put("/api/v1/admin/activity/alerts", {"modes": {"nope": "immediate"}}, format="json").status_code == 400
    assert c.put("/api/v1/admin/activity/alerts", {"modes": {"registration": "hourly"}}, format="json").status_code == 400
    activity.record(world.s1, K.ACTIVE)
    activity.record(world.s1, K.LOGIN)                                       # the same day: one «أول نشاط» notice
    assert Notification.objects.filter(recipient=world.admin, kind="admin_activity_first_activity").count() == 1
    other = make_user("admin2@x.test", Role.ADMIN, is_staff=True)               # another owner keeps the default (off)
    assert not Notification.objects.filter(recipient=other, kind="admin_activity_first_activity").exists()


def test_session_outcome_notices_need_attendance_and_come_once(world):
    now = timezone.now()
    OwnerAlertPref.objects.create(admin=world.admin, event="session_completed", mode="immediate")
    held = sess(world.t1, now - timedelta(hours=2), 45, [world.s1], {world.s1.pk: "present"})
    silent = sess(world.t2, now - timedelta(hours=3), 45, [world.s2])
    joined = sess(world.t2, now - timedelta(hours=5), 45, [world.s1])
    activity.session_joined(world.t2, joined)
    recent = sess(world.t1, now - timedelta(minutes=50), 45, [world.s2])        # ended 5 minutes ago: too early to say
    owner_alerts.session_outcomes(now)
    owner_alerts.session_outcomes(now)
    got = Notification.objects.filter(recipient=world.admin, kind__startswith="admin_activity_")
    assert got.filter(kind="admin_activity_session_completed").count() == 1
    absent = got.filter(kind="admin_activity_teacher_absent")
    assert absent.count() == 1 and absent.first().dedupe_key.startswith(f"owner:teacher_absent:occ:{silent.pk}:")
    assert not got.filter(dedupe_key__contains=f"occ:{recent.pk}:").exists() and not got.filter(dedupe_key__contains=f"occ:{joined.pk}:").exists()
    assert held.pk


def test_daily_digest_once_per_day(world):
    now = timezone.now()
    sess(world.t1, now - timedelta(hours=1, minutes=30), 45, [world.s1], {world.s1.pk: "absent"})
    with_digest = owner_alerts.daily_digest(now, force=True)
    again = owner_alerts.daily_digest(now, force=True)
    n = Notification.objects.filter(recipient=world.admin, kind="admin_activity_digest")
    if activity.cairo_day(now - timedelta(hours=1, minutes=30)) == activity.cairo_day(now):
        assert with_digest == 1 and again == 0 and n.count() == 1 and "غياب طالب: 1" in n.first().body


def test_report_moment_is_cairo_local_and_dst_aware():
    settings_set(owner_report_weekday=4, owner_report_hour=20)
    # Summer (UTC+3): Friday 3 July 2026 20:00 Cairo = 17:00 UTC.
    d, m = owner_alerts.report_moment(datetime(2026, 7, 3, 17, 30, tzinfo=ZoneInfo("UTC")))
    assert d == date(2026, 7, 3) and m == datetime(2026, 7, 3, 17, 0, tzinfo=ZoneInfo("UTC"))
    d, m = owner_alerts.report_moment(datetime(2026, 7, 3, 16, 59, tzinfo=ZoneInfo("UTC")))       # 19:59 Cairo: last week's
    assert d == date(2026, 6, 26)
    # Winter (UTC+2): Friday 4 December 2026 20:00 Cairo = 18:00 UTC.
    d, m = owner_alerts.report_moment(datetime(2026, 12, 4, 18, 0, tzinfo=ZoneInfo("UTC")))
    assert d == date(2026, 12, 4) and m == datetime(2026, 12, 4, 18, 0, tzinfo=ZoneInfo("UTC"))


def test_weekly_report_once_with_comparison_and_teachers(world):
    settings_set(owner_report_weekday=4, owner_report_hour=20)
    now = timezone.now()
    day, moment = owner_alerts.report_moment(now)
    sess(world.t1, datetime.combine(day - timedelta(days=2), time(9), CAIRO), 60, [world.s1], {world.s1.pk: "present"})
    sess(world.t1, datetime.combine(day - timedelta(days=9), time(9), CAIRO), 60, [world.s1], {world.s1.pk: "absent"})
    activity.record(world.s1, K.ACTIVE, at=datetime.combine(day - timedelta(days=1), time(12), CAIRO))
    rep = owner_alerts.weekly_report(moment + timedelta(minutes=5))
    assert rep is not None and rep.week_start == day - timedelta(days=6)
    assert owner_alerts.weekly_report(moment + timedelta(hours=1)) is None                     # never twice
    assert WeeklyReport.objects.count() == 1
    t = rep.data["totals"]
    assert t["completed"] == 1 and t["active"] == 1 and rep.data["previous"]["missed"] == 1 and rep.data["change"]["completed"] == 1
    assert rep.data["teachers"][0]["id"] == world.t1.pk
    n = Notification.objects.filter(recipient=world.admin, kind="admin_activity_weekly_report")
    assert n.count() == 1 and n.first().data["admin_section"] == "activity"
    assert owner_alerts.weekly_report(moment + timedelta(days=3)) is None                     # too late to send an old one
    c = client_for(world.admin)
    assert c.get("/api/v1/admin/activity/reports").json()["results"][0]["week_start"] == rep.week_start.isoformat()
    assert c.get(f"/api/v1/admin/activity/reports/{rep.week_start}").json()["totals"]["completed"] == 1


def test_weekly_report_off_and_lock_screen_text_is_generic(world):
    from apps.notifications.push import payload_for

    OwnerAlertPref.objects.create(admin=world.admin, event="weekly_report", mode="off")
    day, moment = owner_alerts.report_moment(timezone.now())
    owner_alerts.weekly_report(moment + timedelta(minutes=1))
    assert not Notification.objects.filter(recipient=world.admin, kind="admin_activity_weekly_report").exists()
    p = payload_for("admin_activity_teacher_absent", admin_section="activity")
    assert p["url"] == "/admin/#/admin/activity" and "الأستاذ" not in p["body"]


def test_retention_and_hourly_command(world):
    settings_set(activity_retention_days=30)
    activity.record(world.s1, K.ACTIVE, at=timezone.now() - timedelta(days=40))
    activity.record(world.s1, K.ACTIVE)
    call_command("owner_activity")
    assert ActivityEvent.objects.filter(user=world.s1).count() == 1


def test_data_is_preserved(world):
    """Analytics only read: sessions, bookings and attendance are never changed by reports or notices."""
    now = timezone.now()
    o = sess(world.t1, now - timedelta(hours=3), 45, [world.s1])
    before = list(Booking.objects.values_list("pk", "status", "attendance"))
    owner_alerts.session_outcomes(now)
    owner_alerts.daily_digest(now, force=True)
    owner_alerts.weekly_report(force=True)
    client_for(world.admin).get("/api/v1/admin/activity/summary", {"trends": "1"})
    assert list(Booking.objects.values_list("pk", "status", "attendance")) == before
    o.refresh_from_db()
    assert o.status == "scheduled"


def test_csv_export_keeps_formula_like_names_as_text(world):
    """M2: the activity export applies the same CSV-injection rule as the other exports."""
    world.s1.full_name = "@SUM(1+1)"
    world.s1.save(update_fields=["full_name"])
    activity.record(world.s1, K.ACTIVE)
    body = client_for(world.admin).get("/api/v1/admin/activity/users", {"export": "csv"}).content.decode("utf-8-sig")
    assert "'@SUM(1+1)" in body and "\n@SUM" not in body
