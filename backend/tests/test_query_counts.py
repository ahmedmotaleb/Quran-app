"""M6 / M9: list and export endpoints whose query count must not grow with the number of rows."""
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import TeacherAssignment
from apps.learning.models import Assignment, AssignmentStatus, ReviewSchedule
from apps.learning.reviews import _today

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db


def queries(fn):
    with CaptureQueriesContext(connection) as ctx:
        fn()
    return len(ctx.captured_queries)


# ---- M6: GET /assignments ----------------------------------------------------------------------------------------------
def schedule(teacher, student, *, due, open_task=False):
    src = Assignment.objects.create(student=student, teacher=teacher, kind="hifz", title="حفظ", surah=67, ayah_from=1, ayah_to=10,
                                    due_at=timezone.now(), status=AssignmentStatus.ACCEPTED)
    sch = ReviewSchedule.objects.create(student=student, teacher=teacher, source=src, surah=67, ayah_from=1, ayah_to=10, next_due=due)
    if open_task:
        Assignment.objects.create(student=student, teacher=teacher, kind="review", title="مراجعة", surah=67, ayah_from=1, ayah_to=10,
                                  due_at=timezone.now(), review_schedule=sch, review_cycle=1)
    return sch


def add_students(teacher, n, start):
    """Students with the usual mix: a review not due yet, and a due review whose task is already open."""
    for i in range(start, start + n):
        s = make_user(f"q{i}@x.test")
        TeacherAssignment.objects.create(teacher=teacher, student=s)
        schedule(teacher, s, due=_today(s) + timedelta(days=5))
        schedule(teacher, s, due=_today(s) - timedelta(days=1), open_task=True)


def test_assignment_list_queries_do_not_grow_with_students(world):
    c = client_for(world.t1)
    add_students(world.t1, 5, 0)
    c.get("/api/v1/assignments")
    small = queries(lambda: c.get("/api/v1/assignments"))
    add_students(world.t1, 25, 5)
    c.get("/api/v1/assignments")
    large = queries(lambda: c.get("/api/v1/assignments"))
    print(f"M6 queries: 6 students={small}, 31 students={large}")
    assert large == small, (small, large)        # before the fix: 30 -> 155 (about 5 per student)


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago", "Africa/Cairo"])   # UTC+14, UTC-11
def test_due_reviews_are_still_generated_in_every_time_zone(world, tz):
    s = make_user(f"tz-{tz.split('/')[1].lower()}@x.test", timezone=tz)
    TeacherAssignment.objects.create(teacher=world.t1, student=s)
    due = schedule(world.t1, s, due=_today(s))
    later = schedule(world.t1, s, due=_today(s) + timedelta(days=1))
    client_for(world.t1).get("/api/v1/assignments")
    assert Assignment.objects.filter(review_schedule=due).count() == 1
    assert Assignment.objects.filter(review_schedule=later).count() == 0


# ---- M9: admin activity list and CSV export ------------------------------------------------------------------------------
def old_person_sessions(user, start, end, now):
    """The per-user implementation before M9, kept as the oracle for the batched counters."""
    from collections import Counter

    from apps.core.activity import _sessions
    from apps.scheduling.models import Booking
    from apps.scheduling.week_report import result_of

    out = Counter()
    if user.role == "teacher":
        for o in _sessions(start, end, teacher_id=user.pk):
            r = result_of(o, [b for b in o.bookings.all() if b.status == "confirmed"], now)
            if r != "cancelled":
                out["sessions"] += 1
            out[{"held": "completed", "absent": "missed", "unmarked": "unconfirmed"}.get(r, r)] += 1
    else:
        for b in Booking.objects.filter(student=user, status="confirmed", occurrence__starts_at__gte=start, occurrence__starts_at__lt=end).exclude(
                occurrence__status="cancelled").select_related("occurrence"):
            out["sessions"] += 1
            if b.occurrence.ends_at > now:
                out["upcoming"] += 1
            elif b.attendance in ("present", "late"):
                out["completed"] += 1
            elif b.attendance in ("absent", "excused"):
                out["missed"] += 1
            else:
                out["unconfirmed"] += 1
    return {k: out[k] for k in ("sessions", "completed", "missed", "unconfirmed", "upcoming", "cancelled")}


def add_classes(n, start):
    """n teachers, each with two students and a mix of held, missed, unmarked, cancelled and upcoming sessions."""
    from apps.scheduling.models import Booking, SessionOccurrence

    now = timezone.now().replace(microsecond=0)
    for i in range(start, start + n):
        t = make_user(f"ct{i}@x.test", role="teacher")
        a, b = make_user(f"ca{i}@x.test"), make_user(f"cb{i}@x.test")
        for k, (hours, att, status) in enumerate([(-50, {a: "present", b: "absent"}, "scheduled"), (-26, {a: "", b: ""}, "scheduled"),
                                                  (-28, {a: "absent", b: "excused"}, "scheduled"), (-30, {a: "late"}, "cancelled"),
                                                  (20, {a: "", b: ""}, "scheduled")]):
            o = SessionOccurrence.objects.create(teacher=t, starts_at=now + timedelta(hours=hours), ends_at=now + timedelta(hours=hours, minutes=45),
                                                 capacity=2, kind="group", status=status)
            for s, v in att.items():
                Booking.objects.create(occurrence=o, student=s, idempotency_key=f"c-{o.pk}-{s.pk}", attendance=v)


def period():
    from apps.core.activity import cairo_day

    d = cairo_day()
    return {"from": (d - timedelta(days=5)).isoformat(), "to": (d + timedelta(days=3)).isoformat()}


def test_activity_export_and_list_queries_do_not_grow_with_users(world):
    c = client_for(world.admin)
    csv_q = lambda: c.get("/api/v1/admin/activity/users", {**period(), "export": "csv"})   # noqa: E731
    page_q = lambda: c.get("/api/v1/admin/activity/users", period())                     # noqa: E731
    add_classes(2, 0)
    csv_q(), page_q()
    small = (queries(csv_q), queries(page_q))
    add_classes(10, 2)
    large = (queries(csv_q), queries(page_q))
    print(f"M9 queries (csv, page): 6+ users={small}, 30+ users={large}")
    # never more with more users (fewer when a page has no teachers: that query is skipped). Before: (17, 17) -> (57, 24)
    assert large[0] <= small[0] and large[1] <= small[1], (small, large)


def test_batched_counters_match_the_per_user_oracle(world):
    from apps.accounts.models import User
    from apps.core.activity import _people_sessions, day_start

    add_classes(3, 0)
    p = period()
    from datetime import date

    a, b = date.fromisoformat(p["from"]), date.fromisoformat(p["to"])
    now = timezone.now()
    users = list(User.objects.filter(role__in=["student", "teacher", "parent"]).order_by("pk"))
    rows = _people_sessions(users, day_start(a), day_start(b + timedelta(days=1)), now)
    for u in users:
        assert rows[u.pk] == old_person_sessions(u, day_start(a), day_start(b + timedelta(days=1)), now), u.email
    assert any(r["completed"] for r in rows.values()) and any(r["missed"] for r in rows.values()) and any(r["upcoming"] for r in rows.values())


# ---- M7: the minute poll (GET /notifications/unread) -----------------------------------------------------------------------
def test_unread_poll_does_not_grow_with_upcoming_sessions(world):
    """Reminders that already exist are not re-inserted on every poll (a failed INSERT per session per minute)."""
    from apps.notifications.models import Notification
    from apps.scheduling.models import Booking

    from .conftest import occurrence

    c = client_for(world.s1)

    def book(h):
        Booking.objects.create(occurrence=occurrence(world.t1, in_hours=h), student=world.s1, idempotency_key=f"u{h}")

    book(3)
    c.get("/api/v1/notifications/unread")
    one = queries(lambda: c.get("/api/v1/notifications/unread"))
    for h in (5, 7, 9, 11):
        book(h)
    c.get("/api/v1/notifications/unread")                                    # creates the 4 new reminders once
    assert Notification.objects.filter(recipient=world.s1, kind="session_reminder").count() == 5
    five = queries(lambda: c.get("/api/v1/notifications/unread"))
    print(f"M7 unread queries: 1 upcoming session={one}, 5 upcoming sessions={five}")
    assert five == one, (one, five)                                          # before: 10 -> 26
    book(13)
    c.get("/api/v1/notifications/unread")
    assert Notification.objects.filter(recipient=world.s1, kind="session_reminder").count() == 6   # a new one still appears


def test_soon_tick_touches_the_shared_cache_at_most_once_a_minute_per_process(world, monkeypatch):
    from django.core.cache import cache

    from apps.notifications import views

    calls = []
    real = cache.add
    monkeypatch.setattr(cache, "add", lambda k, *a, **kw: (calls.append(k) if k == "session_soon_tick" else None) or real(k, *a, **kw))
    views._soon_tick_after = 0.0
    c = client_for(world.s1)
    for _ in range(5):
        c.get("/api/v1/notifications/unread")
    assert calls == ["session_soon_tick"]


# ---- L5: the "joinable" set on booking lists -----------------------------------------------------------------------------
def test_joinable_set_reads_only_the_callers_bookings(world):
    """L5: the set behind can_join used to load every joinable booking in the system on every booking request."""
    from apps.scheduling.models import Booking

    from .conftest import occurrence

    mine = Booking.objects.create(occurrence=occurrence(world.t1, in_hours=0.05), student=world.s1, idempotency_key="mine")
    for i in range(20):
        s, t = make_user(f"j{i}@x.test"), make_user(f"jt{i}@x.test", role="teacher")
        Booking.objects.create(occurrence=occurrence(t, in_hours=0.05), student=s, idempotency_key=f"j{i}")
    c = client_for(world.s1)
    with CaptureQueriesContext(connection) as ctx:
        r = c.get("/api/v1/bookings")
    assert [b["can_join"] for b in r.json()["results"] if b["id"] == mine.pk] == [True]
    joinable = [q["sql"] for q in ctx.captured_queries if q["sql"].startswith('SELECT "scheduling_booking"."id" AS "pk" FROM')]
    assert len(joinable) == 1 and f'"scheduling_booking"."student_id" = {world.s1.pk}' in joinable[0], joinable
