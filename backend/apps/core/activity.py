"""«نشاط المستخدمين» (owner request, 3 Dec 2026): what people really do in HALQA, measured on the server.

Recording (`record()`), only where the action happens:
- login (every sign-in path: password, phone, providers, invitation), registration;
- app use: the app sends a heartbeat (POST me/activity) when it is opened or comes back to the foreground. Background
  polls (unread count, push, diagnostics), notification deliveries and scheduled jobs never call it;
- a session joined («انضم» by a student, or the teacher opening the meeting from HALQA), attendance recorded by a
  teacher, a recitation submitted, teacher feedback submitted, a session cancelled.
One row per (person, kind, Cairo day, reference): repeats add nothing. Rows older than
AppSettings.activity_retention_days are deleted by the hourly job. Nothing private is stored (no content, no
recordings, no tokens: a reference is only "occ:<id>" / "booking:<id>").

Session figures come from the scheduling tables themselves (week_report.result_of):
- completed («انعقدت») only when at least one participant is marked present / late (by the teacher, or on joining);
  an ended session is NEVER counted as completed because its time passed;
- missed = everyone absent / excused; unconfirmed = ended without attendance; cancelled; upcoming; in progress;
- «مدة التدريس» is the scheduled length of completed sessions: HALQA cannot see inside Meet / Zoom, so it is shown
  as an estimate, never as a measured duration.
Analytics need `activity.view`; the CSV export also `exports.create`.
"""
from __future__ import annotations

import csv
import io
import logging
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminRole
from apps.core.exceptions import ApiError

from .models import ActivityEvent

log = logging.getLogger(__name__)
CAIRO = ZoneInfo("Africa/Cairo")
K = ActivityEvent.Kind
LEARNING_ROLES = ("student", "teacher", "parent")
ACTIVE_EVERY = timedelta(minutes=5)
INACTIVE_AFTER = 30   # days without any activity


def cairo_day(dt: datetime | None = None) -> date:
    return (dt or timezone.now()).astimezone(CAIRO).date()


def day_start(d: date) -> datetime:
    return datetime.combine(d, time(0), CAIRO)


# ---- recording -----------------------------------------------------------------------------------------------------
def record(user, kind: str, ref: str = "", at: datetime | None = None) -> bool:
    """Store one meaningful action (deduplicated per day). Returns True when it is the first of its kind today.
    Never raises: activity is a measurement and must not break the action itself."""
    try:
        if user is None or not getattr(user, "pk", None) or user.role == "admin":
            return False
        at = at or timezone.now()
        try:
            with transaction.atomic():
                ActivityEvent.objects.create(user=user, kind=kind, role=user.role, day=cairo_day(at), at=at, ref=ref[:40])
        except IntegrityError:
            return False
        if kind in (K.LOGIN, K.ACTIVE):
            _touch(user, at)
            if not ActivityEvent.objects.filter(user=user, day=cairo_day(at), kind__in=(K.LOGIN, K.ACTIVE)).exclude(kind=kind).exists():
                from . import owner_alerts

                owner_alerts.emit_later("first_activity", f"أول نشاط اليوم: {user.display_name}", _role_ar(user.role),
                                        ref=f"user:{user.pk}:{cairo_day(at)}", link="/admin/#/admin/activity")
        return True
    except Exception:  # noqa: BLE001
        log.exception("activity_record_failed", extra={"kind": kind})
        return False


def session_joined(user, occ) -> None:
    """A participant opened the session's meeting from HALQA. The first one (anyone) means the session started."""
    ref = f"occ:{occ.pk}"
    first = not ActivityEvent.objects.filter(kind=K.SESSION_JOINED, ref=ref).exists()
    record(user, K.SESSION_JOINED, ref)
    if first:
        from . import owner_alerts

        owner_alerts.emit_later("session_started", "بدأت جلسة", f"{occ.teacher.display_name} · {owner_alerts._hm(occ.starts_at)}", ref=ref)


def session_cancelled(by, occ, *, ref: str | None = None, count: int = 1) -> None:
    """A session (or `count` sessions of a weekly series) was cancelled: recorded for the canceller (a teacher; admins
    are not counted) and the owner's «إلغاء جلسة» notice, once per reference."""
    from . import owner_alerts

    ref = ref or f"occ:{occ.pk}"
    record(by, K.SESSION_CANCELLED, ref)
    who = "الإدارة" if getattr(by, "role", "") == "admin" else by.display_name
    body = f"{occ.teacher.display_name} · {owner_alerts._hm(occ.starts_at)} · ألغاها: {who}"
    if count > 1:
        body = f"{count} جلسات من سلسلة {occ.teacher.display_name} · ألغاها: {who}"
    owner_alerts.emit_later("session_cancelled", "أُلغيت جلسة" if count == 1 else "أُلغيت جلسات", body, ref=ref)


def _touch(user, at: datetime) -> None:
    from apps.accounts.models import User

    User.objects.filter(pk=user.pk).filter(Q(last_active_at__isnull=True) | Q(last_active_at__lt=at - ACTIVE_EVERY)).update(last_active_at=at)


def _role_ar(role: str) -> str:
    return {"student": "طالب", "teacher": "معلم", "parent": "ولي أمر"}.get(role, "")


class Heartbeat(APIView):
    """POST: the app is in the foreground (opened, or back from the background). Not called by background polls."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        u = request.user
        if u.role in LEARNING_ROLES and (u.last_active_at is None or timezone.now() - u.last_active_at >= ACTIVE_EVERY):
            record(u, K.ACTIVE)
        return Response(status=204)


# ---- sessions in a period ------------------------------------------------------------------------------------------
def _sessions(start: datetime, end: datetime, teacher_id: int | None = None):
    from apps.scheduling.models import Booking, SessionOccurrence

    from django.db.models import Prefetch

    qs = (SessionOccurrence.objects.filter(starts_at__gte=start, starts_at__lt=end)
          .filter(Q(bookings__isnull=False) | Q(series__isnull=False) | ~Q(creation_key="") | Q(circle__isnull=False))
          .distinct().select_related("teacher").prefetch_related(Prefetch("bookings", queryset=Booking.objects.select_related("student"))))
    if teacher_id:
        qs = qs.filter(teacher_id=teacher_id)
    return qs


def session_stats(start: datetime, end: datetime, now: datetime | None = None) -> dict:
    """Counts for sessions starting in [start, end), each judged from PostgreSQL (see the module notes)."""
    from apps.scheduling.week_report import result_of

    now = now or timezone.now()
    occs = list(_sessions(start, end))
    joined = set(ActivityEvent.objects.filter(kind=K.SESSION_JOINED, ref__in=[f"occ:{o.pk}" for o in occs]).values_list("ref", flat=True))
    res = Counter()
    att = Counter()
    minutes = 0
    teachers: dict[int, dict] = defaultdict(lambda: {"sessions": 0, "completed": 0, "minutes": 0, "missed": 0, "unconfirmed": 0, "cancelled": 0})
    students: dict[int, dict] = defaultdict(lambda: {"sessions": 0, "attended": 0, "absent": 0})
    started = 0
    for o in occs:
        booked = [b for b in o.bookings.all() if b.status == "confirmed"]
        r = result_of(o, booked, now)
        res[r] += 1
        mins = int((o.ends_at - o.starts_at).total_seconds() // 60)
        t = teachers[o.teacher_id]
        t.setdefault("name", o.teacher.display_name)
        t["id"] = o.teacher_id
        if r != "cancelled":
            t["sessions"] += 1
        t["cancelled"] += r == "cancelled"
        if r == "held":
            t["completed"] += 1
            t["minutes"] += mins
            minutes += mins
        t["missed"] += r == "absent"
        t["unconfirmed"] += r == "unmarked"
        if r != "cancelled" and (f"occ:{o.pk}" in joined or any(b.attendance in ("present", "late") for b in booked)):
            started += 1
        if r in ("cancelled", "upcoming"):
            continue
        for b in booked:
            s = students[b.student_id]
            s.setdefault("name", b.student.full_name)
            s["id"] = b.student_id
            s["sessions"] += 1
            if b.attendance in ("present", "late"):
                s["attended"] += 1
            elif b.attendance == "absent":
                s["absent"] += 1
            att[b.attendance or "unmarked"] += 1
    marked = att["present"] + att["late"] + att["absent"] + att["excused"]
    return {
        "scheduled": sum(v for k, v in res.items() if k != "cancelled"), "started": started, "completed": res["held"],
        "missed": res["absent"], "unconfirmed": res["unmarked"], "cancelled": res["cancelled"], "upcoming": res["upcoming"] + res["in_progress"],
        "empty": res["empty"],
        "attendance": {k: att[k] for k in ("present", "late", "absent", "excused", "unmarked")},
        "attendance_rate": round((att["present"] + att["late"]) / marked, 3) if marked else None,
        "teaching_minutes_estimated": minutes,
        "teachers": sorted(teachers.values(), key=lambda x: (-x["completed"], -x["sessions"], x.get("name", ""))),
        "students": sorted(students.values(), key=lambda x: (-x["sessions"], x.get("name", "")))[:50],
    }


def active_users(start_day: date, end_day: date) -> dict:
    """Distinct people with any recorded activity on [start_day, end_day] (Cairo days), by role."""
    rows = (ActivityEvent.objects.filter(day__gte=start_day, day__lte=end_day).values("role")
            .annotate(n=Count("user", distinct=True)))
    by = {r["role"]: r["n"] for r in rows}
    total = ActivityEvent.objects.filter(day__gte=start_day, day__lte=end_day).values("user").distinct().count()
    return {"total": total, **{r: by.get(r, 0) for r in LEARNING_ROLES}}


def summary(start_day: date, end_day: date, now: datetime | None = None) -> dict:
    from apps.accounts.models import AccountStatus, User

    now = now or timezone.now()
    today = cairo_day(now)
    start, end = day_start(start_day), day_start(end_day + timedelta(days=1))
    people = User.objects.filter(role__in=LEARNING_ROLES)
    recent = set(ActivityEvent.objects.filter(day__gt=today - timedelta(days=INACTIVE_AFTER)).values_list("user_id", flat=True).distinct())
    live = people.filter(status=AccountStatus.ACTIVE, is_active=True)
    return {
        "from": start_day.isoformat(), "to": end_day.isoformat(), "timezone": "Africa/Cairo",
        "dau": active_users(today, today), "wau": active_users(today - timedelta(days=6), today),
        "mau": active_users(today - timedelta(days=29), today),
        "period_active": active_users(start_day, end_day),
        "registered_total": {r: people.filter(role=r).count() for r in LEARNING_ROLES},
        "new_registrations": {r: people.filter(role=r, date_joined__gte=start, date_joined__lt=end).count() for r in LEARNING_ROLES},
        "inactive": live.exclude(pk__in=recent).count(), "inactive_days": INACTIVE_AFTER,
        "sessions": session_stats(start, end, now),
        "notes": {"teaching_minutes": "مدة الجلسات المؤكدة حسب موعدها (تقديرية): لا تستطيع الحلقة قياس المدة الفعلية داخل Meet أو Zoom.",
                  "completed": "تُحسب الجلسة منعقدة فقط عند تسجيل حضور طالب واحد على الأقل؛ انتهاء الوقت وحده لا يكفي."},
    }


def trends(now: datetime | None = None, weeks: int = 12, months: int = 6) -> dict:
    """Weekly (Saturday weeks) and monthly: active people, registrations, completed sessions."""
    from apps.accounts.models import User
    from apps.scheduling.week_report import week_bounds

    now = now or timezone.now()
    sat, _, _ = week_bounds(cairo_day(now))
    wk = []
    for i in range(weeks - 1, -1, -1):
        s = sat - timedelta(weeks=i)
        e = s + timedelta(days=6)
        st = session_stats(day_start(s), day_start(e + timedelta(days=1)), now)
        wk.append({"week_start": s.isoformat(), "active": active_users(s, e)["total"], "completed": st["completed"], "scheduled": st["scheduled"],
                   "registrations": User.objects.filter(role__in=LEARNING_ROLES, date_joined__gte=day_start(s), date_joined__lt=day_start(e + timedelta(days=1))).count()})
    mo = []
    first = cairo_day(now).replace(day=1)
    for i in range(months - 1, -1, -1):
        y, m = first.year, first.month - i
        while m <= 0:
            y, m = y - 1, m + 12
        s = date(y, m, 1)
        e = (date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)
        st = session_stats(day_start(s), day_start(e + timedelta(days=1)), now)
        mo.append({"month": s.isoformat()[:7], "active": active_users(s, e)["total"], "completed": st["completed"], "scheduled": st["scheduled"]})
    return {"weeks": wk, "months": mo}


# ---- per person ----------------------------------------------------------------------------------------------------
def _person_sessions(user, start: datetime, end: datetime, now: datetime) -> dict:
    return _people_sessions([user], start, end, now)[user.pk]


def _people_sessions(users, start: datetime, end: datetime, now: datetime) -> dict:
    """Session counters per user id for sessions starting in [start, end): teachers by their sessions' results,
    everyone else by their own confirmed bookings. Two queries (plus one prefetch) for any number of users (M9)."""
    from apps.scheduling.models import Booking
    from apps.scheduling.week_report import result_of

    users = list(users)
    out = {u.pk: Counter() for u in users}
    teachers = [u.pk for u in users if u.role == "teacher"]
    others = [u.pk for u in users if u.role != "teacher"]
    if teachers:
        for o in _sessions(start, end).filter(teacher_id__in=teachers):
            r = result_of(o, [b for b in o.bookings.all() if b.status == "confirmed"], now)
            c = out[o.teacher_id]
            if r != "cancelled":
                c["sessions"] += 1
            c[{"held": "completed", "absent": "missed", "unmarked": "unconfirmed"}.get(r, r)] += 1
    if others:
        for b in Booking.objects.filter(student_id__in=others, status="confirmed", occurrence__starts_at__gte=start,
                                        occurrence__starts_at__lt=end).exclude(occurrence__status="cancelled").select_related("occurrence"):
            c = out[b.student_id]
            c["sessions"] += 1
            if b.occurrence.ends_at > now:
                c["upcoming"] += 1
            elif b.attendance in ("present", "late"):
                c["completed"] += 1
            elif b.attendance in ("absent", "excused"):
                c["missed"] += 1
            else:
                c["unconfirmed"] += 1
    keys = ("sessions", "completed", "missed", "unconfirmed", "upcoming", "cancelled")
    return {pk: {k: c[k] for k in keys} for pk, c in out.items()}


def _event_label(e: ActivityEvent) -> str:
    return ActivityEvent.Kind(e.kind).label


def user_activity(user, now: datetime | None = None) -> dict:
    from apps.scheduling.models import Booking
    from apps.scheduling.week_report import week_bounds

    now = now or timezone.now()
    today = cairo_day(now)
    sat, wstart, wend = week_bounds(today)
    mstart = day_start(today.replace(day=1))
    mend = day_start((today.replace(day=28) + timedelta(days=4)).replace(day=1))
    evs = ActivityEvent.objects.filter(user=user)
    last = evs.aggregate(m=Max("at"))["m"]
    hist = []
    if user.role == "student":
        for b in (Booking.objects.filter(student=user, status="confirmed", occurrence__starts_at__lt=now).exclude(occurrence__status="cancelled")
                  .select_related("occurrence__teacher").order_by("-occurrence__starts_at")[:20]):
            hist.append({"starts_at": b.occurrence.starts_at.isoformat(), "teacher": b.occurrence.teacher.display_name, "attendance": b.attendance or "unmarked"})
    return {
        "user": {"id": user.pk, "name": user.display_name, "role": user.role},
        "last_login": user.last_login.isoformat() if user.last_login else None,
        "last_active": max([x for x in (user.last_active_at, last) if x], default=None).isoformat() if (user.last_active_at or last) else None,
        "active_days_30": evs.filter(day__gt=today - timedelta(days=30)).values("day").distinct().count(),
        "week": {"from": sat.isoformat(), **_person_sessions(user, wstart, wend, now)},
        "month": {"from": today.replace(day=1).isoformat(), **_person_sessions(user, mstart, mend, now)},
        "attendance_history": hist,
        "recent": [{"at": e.at.isoformat(), "kind": e.kind, "label": _event_label(e)} for e in evs.order_by("-at")[:30]],
    }


def _period(request) -> tuple[date, date]:
    from apps.scheduling.week_report import week_bounds

    p = request.query_params
    try:
        a = date.fromisoformat(p["from"]) if p.get("from") else None
        b = date.fromisoformat(p["to"]) if p.get("to") else None
    except ValueError:
        raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"from": ["تاريخ غير صالح."]}) from None
    if a is None or b is None:
        sat, _, _ = week_bounds(cairo_day())
        a, b = a or sat, b or sat + timedelta(days=6)
    if b < a or (b - a).days > 366:
        raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"to": ["فترة غير صالحة (حتى سنة)."]})
    return a, b


def people_rows(request, a: date, b: date):
    """The «المستخدمون» list: filter by name, role, activity status; counts for the period."""
    from apps.accounts.models import User

    p = request.query_params
    now = timezone.now()
    qs = User.objects.filter(role__in=LEARNING_ROLES)
    if p.get("role") in LEARNING_ROLES:
        qs = qs.filter(role=p["role"])
    if p.get("q"):
        qs = qs.filter(Q(full_name__icontains=p["q"].strip()) | Q(email__icontains=p["q"].strip()))
    recent = ActivityEvent.objects.filter(day__gt=cairo_day(now) - timedelta(days=INACTIVE_AFTER)).values("user_id")
    if p.get("status") == "active":
        qs = qs.filter(pk__in=recent)
    elif p.get("status") == "inactive":
        qs = qs.exclude(pk__in=recent)
    qs = qs.annotate(days=Count("activity_events__day", filter=Q(activity_events__day__gte=a, activity_events__day__lte=b), distinct=True),
                     last_ev=Max("activity_events__at")).order_by("-last_active_at", "-last_ev", "full_name")
    return qs


def person_rows(users, a: date, b: date, now) -> list[dict]:
    """person_row for many users with their session counters computed together (M9)."""
    users = list(users)
    counts = _people_sessions(users, day_start(a), day_start(b + timedelta(days=1)), now)
    return [person_row(u, a, b, now, sessions=counts[u.pk]) for u in users]


def person_row(u, a: date, b: date, now, *, sessions: dict | None = None) -> dict:
    s = sessions if sessions is not None else _person_sessions(u, day_start(a), day_start(b + timedelta(days=1)), now)
    last = max([x for x in (u.last_active_at, getattr(u, "last_ev", None)) if x], default=None)
    return {"id": u.pk, "name": u.display_name, "role": u.role, "status": u.status, "last_login": u.last_login.isoformat() if u.last_login else None,
            "last_active": last.isoformat() if last else None, "active_days": u.days, **s}


class AdminActivitySummary(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "activity.view"

    def get(self, request):
        a, b = _period(request)
        out = summary(a, b)
        if request.query_params.get("trends") == "1":
            out["trends"] = trends()
        return Response(out)


class AdminActivityUsers(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "activity.view"

    def get(self, request):
        from apps.accounts.admin_access import require
        from apps.core.pagination import StandardPagination

        a, b = _period(request)
        qs = people_rows(request, a, b)
        now = timezone.now()
        if request.query_params.get("export") == "csv":
            require(request.user, "exports.create")
            from apps.core.audit import audit
            from apps.core.csvsafe import safe_row

            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["الاسم", "الدور", "آخر دخول", "آخر نشاط", "أيام النشاط", "الجلسات", "المنعقدة", "الغياب", "بلا تأكيد"])
            n = 0
            users = list(qs[:5000])
            for k in range(0, len(users), 500):   # counters computed per 500 users, not per user (M9)
                for r in person_rows(users[k:k + 500], a, b, now):
                    w.writerow(safe_row([r["name"], _role_ar(r["role"]), r["last_login"] or "", r["last_active"] or "", r["active_days"],
                                         r["sessions"], r["completed"], r["missed"], r["unconfirmed"]]))
                    n += 1
            audit("admin.activity_exported", actor=request.user, request=request, rows=n, period=f"{a}..{b}")
            resp = HttpResponse("﻿" + buf.getvalue(), content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="halqa-activity-{a}-{b}.csv"'
            return resp
        pg = StandardPagination()
        page = pg.paginate_queryset(qs, request, view=self)
        return pg.get_paginated_response(person_rows(page, a, b, now))


class AdminUserActivity(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "activity.view"

    def get(self, request, pk):
        from apps.accounts.models import User

        u = User.objects.filter(pk=pk, role__in=LEARNING_ROLES).first()
        if u is None:
            raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404)
        return Response(user_activity(u))


def purge_old(now=None) -> int:
    from apps.core.models import AppSettings

    days = max(30, AppSettings.load().activity_retention_days or 365)
    n, _ = ActivityEvent.objects.filter(at__lt=(now or timezone.now()) - timedelta(days=days)).delete()
    return n
