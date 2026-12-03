"""Owner notifications about activity in HALQA (owner request, 3 Dec 2026), over the existing in-app inbox and Web Push.

Each administrator with `activity.view` chooses per event: فوري / ملخص يومي / ملخص أسبوعي / متوقف. Frequent events are
off by default. Notices carry counts and names only (never recordings, messages, passwords or tokens); a phone shows
only the generic admin text (push.GENERIC "admin_activity") and a tap opens «نشاط المستخدمين».
Duplicates are impossible: every notice has a dedupe key (notifications are unique per recipient and key), digests
once per day / week, and the weekly report once per week (core_weekly_report.week_start is unique).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminRole
from apps.core.exceptions import ApiError

from .models import AppSettings, OwnerAlertPref, WeeklyReport

log = logging.getLogger(__name__)
M = OwnerAlertPref.Mode
LINK = "/admin/#/admin/activity"

# event: (label, default mode)
EVENTS: dict[str, tuple[str, str]] = {
    "registration": ("تسجيل مستخدم جديد", M.IMMEDIATE),
    "first_activity": ("أول دخول أو نشاط للمستخدم في اليوم", M.OFF),
    "session_started": ("بدء جلسة", M.OFF),
    "session_completed": ("انعقاد جلسة (بعد تسجيل الحضور)", M.OFF),
    "session_cancelled": ("إلغاء جلسة", M.DAILY),
    "teacher_absent": ("جلسة انتهت دون حضور مسجَّل للمعلم", M.IMMEDIATE),
    "student_absent": ("غياب طالب", M.DAILY),
    "weekly_report": ("التقرير الأسبوعي", M.IMMEDIATE),
}
DIGEST_LABELS = {
    "registration": "تسجيل جديد", "first_activity": "مستخدم نشط", "session_started": "جلسة بدأت",
    "session_completed": "جلسة انعقدت", "session_cancelled": "جلسة ملغاة", "teacher_absent": "جلسة بلا حضور معلم مسجَّل",
    "student_absent": "غياب طالب",
}


def recipients():
    from apps.accounts.admin_access import admins_with

    return admins_with("activity.view")


def modes_of(admin) -> dict[str, str]:
    saved = dict(OwnerAlertPref.objects.filter(admin=admin).values_list("event", "mode"))
    return {e: saved.get(e, d) for e, (_, d) in EVENTS.items()}


def emit(event: str, title: str, body: str = "", *, ref: str, link: str = LINK) -> int:
    """Tell every administrator who wants this event immediately. Once per (event, ref, admin). Never raises."""
    from apps.notifications.services import notify

    sent = 0
    try:
        for a in recipients():
            if modes_of(a).get(event) != M.IMMEDIATE:
                continue
            sent += bool(notify(a, f"admin_activity_{event}", title, body, link=link, dedupe=f"owner:{event}:{ref}:a{a.pk}",
                                data={"admin_section": "activity", "event": event}))
    except Exception:  # noqa: BLE001
        log.exception("owner_alert_failed", extra={"event": event})
    return sent


def emit_later(event: str, title: str, body: str = "", *, ref: str, link: str = LINK) -> None:
    """After the surrounding transaction commits (an action that rolls back alerts nobody)."""
    transaction.on_commit(lambda: emit(event, title, body, ref=ref, link=link))


# ---- counts for digests --------------------------------------------------------------------------------------------
def counts(start_day: date, end_day: date, now: datetime | None = None) -> dict[str, int]:
    """How many of each event happened on the Cairo days [start_day, end_day]."""
    from apps.accounts.models import User
    from apps.scheduling.models import Booking

    from .activity import LEARNING_ROLES, active_users, day_start, session_stats
    from .models import ActivityEvent

    s, e = day_start(start_day), day_start(end_day + timedelta(days=1))
    st = session_stats(s, e, now)
    return {
        "registration": User.objects.filter(role__in=LEARNING_ROLES, date_joined__gte=s, date_joined__lt=e).count(),
        "first_activity": active_users(start_day, end_day)["total"],
        "session_started": st["started"],
        "session_completed": st["completed"],
        "session_cancelled": st["cancelled"],
        "teacher_absent": teacher_absent_count(s, e, now),
        "student_absent": Booking.objects.filter(attendance="absent", occurrence__starts_at__gte=s, occurrence__starts_at__lt=e).count(),
    } | {"_events": ActivityEvent.objects.filter(day__gte=start_day, day__lte=end_day).count()}


def _ended_without_teacher(start: datetime, end: datetime, now: datetime | None = None):
    """Sessions in [start, end) that have ended, had students, and where nobody joined from HALQA and no attendance
    was recorded. HALQA cannot see inside Meet / Zoom, so this means «not recorded», not «proved absent»."""
    from apps.scheduling.week_report import result_of

    from .activity import _sessions
    from .models import ActivityEvent

    now = now or timezone.now()
    occs = [o for o in _sessions(start, end) if o.ends_at <= now]
    joined = set(ActivityEvent.objects.filter(kind=ActivityEvent.Kind.SESSION_JOINED, ref__in=[f"occ:{o.pk}" for o in occs])
                 .values_list("ref", flat=True))
    for o in occs:
        r = result_of(o, [b for b in o.bookings.all() if b.status == "confirmed"], now)
        if r == "unmarked" and f"occ:{o.pk}" not in joined:
            yield o


def teacher_absent_count(start: datetime, end: datetime, now: datetime | None = None) -> int:
    return sum(1 for _ in _ended_without_teacher(start, end, now))


def digest_text(c: dict[str, int], events: list[str]) -> str:
    parts = [f"{DIGEST_LABELS[e]}: {c[e]}" for e in events if c.get(e)]
    return " · ".join(parts)


# ---- the hourly steps ----------------------------------------------------------------------------------------------
def session_outcomes(now: datetime | None = None) -> int:
    """For sessions that ended in the last day: «انعقدت» once attendance shows someone present; «بلا حضور معلم
    مسجَّل» 30 minutes after the end when nobody joined and nothing was recorded. Never based on the time alone."""
    from apps.scheduling.week_report import result_of

    from .activity import _sessions

    now = now or timezone.now()
    n = 0
    for o in _sessions(now - timedelta(hours=30), now):
        if o.ends_at > now:
            continue
        r = result_of(o, [b for b in o.bookings.all() if b.status == "confirmed"], now)
        if r == "held":
            n += emit("session_completed", "انعقدت جلسة", f"{o.teacher.display_name} · {_hm(o.starts_at)}", ref=f"occ:{o.pk}")
    for o in _ended_without_teacher(now - timedelta(hours=30), now - timedelta(minutes=30), now):
        if o.ends_at <= now - timedelta(minutes=30):
            n += emit("teacher_absent", "جلسة انتهت دون حضور مسجَّل",
                      f"{o.teacher.display_name} · {_hm(o.starts_at)} — لم يُسجَّل الحضور ولم يدخل أحد من الحلقة.",
                      ref=f"occ:{o.pk}")
    return n


def _hm(dt: datetime) -> str:
    from .activity import CAIRO

    return dt.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M") + " (القاهرة)"


def daily_digest(now: datetime | None = None, force: bool = False) -> int:
    from apps.notifications.services import notify

    from .activity import CAIRO

    now = now or timezone.now()
    cfg = AppSettings.load()
    local = now.astimezone(CAIRO)
    if not force and local.hour < cfg.owner_digest_hour:
        return 0
    today = local.date()
    c = None
    sent = 0
    for a in recipients():
        evs = [e for e, m in modes_of(a).items() if m == M.DAILY and e != "weekly_report"]
        if not evs:
            continue
        c = c or counts(today, today, now)
        text = digest_text(c, evs)
        if not text:
            continue
        sent += bool(notify(a, "admin_activity_digest", "ملخص اليوم", text, link=LINK, dedupe=f"owner-digest:{today}:a{a.pk}",
                            data={"admin_section": "activity"}))
    return sent


def report_moment(now: datetime, cfg=None) -> tuple[date, datetime]:
    """The latest scheduled report time at or before `now` (configured weekday and hour, Cairo, DST-aware): the
    report covers the 7 Cairo days ending on that day."""
    from .activity import CAIRO

    cfg = cfg or AppSettings.load()
    local = now.astimezone(CAIRO)
    d = local.date() - timedelta(days=(local.date().weekday() - cfg.owner_report_weekday) % 7)
    moment = datetime.combine(d, time(cfg.owner_report_hour), CAIRO)
    if moment > now:
        d -= timedelta(days=7)
        moment = datetime.combine(d, time(cfg.owner_report_hour), CAIRO)
    return d, moment


def _brief(s: dict) -> dict:
    st = s["sessions"]
    return {"active": s["period_active"]["total"], "active_teachers": s["period_active"]["teacher"], "active_students": s["period_active"]["student"],
            "new_users": sum(s["new_registrations"].values()), "scheduled": st["scheduled"], "completed": st["completed"],
            "cancelled": st["cancelled"], "missed": st["missed"], "unconfirmed": st["unconfirmed"],
            "teaching_minutes_estimated": st["teaching_minutes_estimated"], "attendance_rate": st["attendance_rate"]}


def build_report(last_day: date, now: datetime | None = None) -> dict:
    from .activity import summary

    now = now or timezone.now()
    first = last_day - timedelta(days=6)
    cur = summary(first, last_day, now)
    prev = summary(first - timedelta(days=7), last_day - timedelta(days=7), now)
    a, b = _brief(cur), _brief(prev)
    return {
        "from": first.isoformat(), "to": last_day.isoformat(), "timezone": "Africa/Cairo",
        "totals": a, "previous": b,
        "change": {k: (a[k] - b[k]) if isinstance(a[k], int) and isinstance(b[k], int) else None for k in a},
        "new_registrations": cur["new_registrations"], "registered_total": cur["registered_total"],
        "attendance": cur["sessions"]["attendance"],
        "teachers": cur["sessions"]["teachers"],
        "notes": cur["notes"],
    }


def weekly_report(now: datetime | None = None, force: bool = False) -> WeeklyReport | None:
    """Generate and deliver the weekly report once (when its time has come, at most 2 days late)."""
    from apps.notifications.services import notify

    now = now or timezone.now()
    cfg = AppSettings.load()
    day, moment = report_moment(now, cfg)
    if not force and now - moment > timedelta(days=2):
        return None
    start = day - timedelta(days=6)
    if WeeklyReport.objects.filter(week_start=start).exists():
        return None
    data = build_report(day, now)
    try:
        with transaction.atomic():
            rep = WeeklyReport.objects.create(week_start=start, data=data)
    except IntegrityError:
        return None   # another run made it
    t = data["totals"]
    rate = f"{round(t['attendance_rate'] * 100)}٪" if t["attendance_rate"] is not None else "—"
    body = (f"{start} → {day}: {t['active']} مستخدم نشط · {t['new_users']} تسجيل جديد · {t['completed']} جلسة منعقدة من {t['scheduled']}"
            f" · الحضور {rate}")
    link = f"{LINK}?report={start}"
    for a in recipients():
        modes = modes_of(a)
        if modes["weekly_report"] != M.OFF:
            notify(a, "admin_activity_weekly_report", "تقرير الأسبوع جاهز", body, link=link, dedupe=f"owner-week:{start}:a{a.pk}",
                   data={"admin_section": "activity", "report": start.isoformat()})
        evs = [e for e, m in modes.items() if m == M.WEEKLY and e != "weekly_report"]
        if evs:
            text = digest_text(counts(start, day, now), evs)
            if text:
                notify(a, "admin_activity_digest", "ملخص الأسبوع", text, link=link, dedupe=f"owner-week-digest:{start}:a{a.pk}",
                       data={"admin_section": "activity"})
    return rep


# ---- views ---------------------------------------------------------------------------------------------------------
class AdminOwnerAlerts(APIView):
    """GET / PUT the signed-in administrator's own notice choices (`activity.view`)."""

    permission_classes = [IsAdminRole]
    admin_perm = "activity.view"

    def get(self, request):
        cfg = AppSettings.load()
        modes = modes_of(request.user)
        return Response({"events": [{"event": e, "label": lbl, "mode": modes[e], "default": d} for e, (lbl, d) in EVENTS.items()],
                         "modes": [{"value": v, "label": lbl} for v, lbl in M.choices],
                         "schedule": {"weekday": cfg.owner_report_weekday, "hour": cfg.owner_report_hour, "digest_hour": cfg.owner_digest_hour,
                                      "timezone": "Africa/Cairo", "retention_days": cfg.activity_retention_days}})

    def put(self, request):
        from apps.core.audit import audit

        data = request.data.get("modes") if isinstance(request.data, dict) else None
        if not isinstance(data, dict) or not data:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"modes": ["مطلوب."]})
        for e, m in data.items():
            if e not in EVENTS or m not in M.values:
                raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"modes": [f"قيمة غير صالحة: {e}"]})
        with transaction.atomic():
            for e, m in data.items():
                OwnerAlertPref.objects.update_or_create(admin=request.user, event=e, defaults={"mode": m})
        audit("admin.owner_alerts_changed", actor=request.user, request=request, **{e: m for e, m in data.items()})
        return self.get(request)


class AdminWeeklyReports(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "activity.view"

    def get(self, request, week=None):
        if week:
            try:
                d = date.fromisoformat(week)
            except ValueError:
                raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404) from None
            r = WeeklyReport.objects.filter(week_start=d).first()
            if r is None:
                raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404)
            return Response({"week_start": r.week_start.isoformat(), "generated_at": r.generated_at.isoformat(), **r.data})
        cfg = AppSettings.load()
        day, moment = report_moment(timezone.now(), cfg)
        nxt = moment + timedelta(days=7)
        rows = [{"week_start": r.week_start.isoformat(), "generated_at": r.generated_at.isoformat(), "totals": r.data.get("totals", {})}
                for r in WeeklyReport.objects.all()[:26]]
        return Response({"results": rows, "next_at": nxt.isoformat()})
