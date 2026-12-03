"""Admin session management in the unified «الحلقات» page (owner request, 3 Dec 2026).

- POST admin/sessions: a one-off session for a teacher with one or more students (`sessions.manage`). An admin may
  seat any active student; clashes are refused. The teacher and the students are notified.
- PATCH admin/sessions/<id>: reschedule (start, length) or change the title / meeting link of a session that has not
  started (the link may also be set while it is running). Participants and the teacher are notified; audited.
- GET admin/circles/log: «السجل», the scheduling changes from the audit log (`sessions.view`), paginated.
Cancelling stays admin/sessions/<id>/cancel; participants stay admin/sessions/<id>/participants.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import AccountStatus, Role, User
from apps.accounts.permissions import IsAdminRole
from apps.core.audit import audit
from apps.core.exceptions import ApiError
from apps.core.timefmt import when as local_when

from .models import Booking, SessionOccurrence

GRACE = timedelta(minutes=2)


def _bad(field: str, msg: str) -> ApiError:
    return ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {field: [msg]})


def _link(raw: str) -> tuple[str, str]:
    from .meeting import InvalidMeetingLink, normalize, provider_for

    if not raw.strip():
        return "", ""
    try:
        url = normalize(raw)
        return url, provider_for(url)
    except InvalidMeetingLink as e:
        raise _bad("meeting_url", str(e)) from None


def _check_start(start: datetime) -> None:
    now = timezone.now()
    if timezone.is_naive(start):
        raise _bad("starts_at", "الوقت يجب أن يتضمن المنطقة الزمنية.")
    if start < now - GRACE:
        raise _bad("starts_at", "هذا الوقت مضى. اختر الوقت الحالي أو وقتًا لاحقًا.")
    if start > now + timedelta(days=120):
        raise _bad("starts_at", "اختر موعدًا خلال أربعة أشهر.")


class SessionCreateIn(serializers.Serializer):
    teacher = serializers.IntegerField()
    students = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)
    kind = serializers.ChoiceField(choices=["individual", "group"], required=False)
    starts_at = serializers.DateTimeField()
    minutes = serializers.IntegerField(min_value=15, max_value=180)
    topic = serializers.ChoiceField(choices=SessionOccurrence.Topic.choices, required=False, default="")
    title = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    meeting_url = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    request_id = serializers.CharField(min_length=8, max_length=64)


class SessionEditIn(serializers.Serializer):
    starts_at = serializers.DateTimeField(required=False)
    minutes = serializers.IntegerField(min_value=15, max_value=180, required=False)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True)
    meeting_url = serializers.CharField(max_length=500, required=False, allow_blank=True)


def admin_session_out(o: SessionOccurrence) -> dict:
    booked = [b for b in o.bookings.all() if b.status == Booking.Status.CONFIRMED]
    return {"id": o.pk, "teacher": {"id": o.teacher_id, "name": o.teacher.display_name}, "starts_at": o.starts_at.isoformat(),
            "ends_at": o.ends_at.isoformat(), "kind": o.kind, "title": o.title, "topic": o.topic, "status": o.status,
            "meeting_url": o.meeting_url, "students": [{"id": b.student_id, "name": b.student.full_name} for b in booked]}


def _reload(pk: int) -> SessionOccurrence:
    return SessionOccurrence.objects.select_related("teacher").prefetch_related("bookings__student").get(pk=pk)


class AdminSessionCreate(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "sessions.manage"

    def post(self, request):
        from apps.notifications.services import after_commit

        from . import series as S

        s = SessionCreateIn(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        key = f"admin:{d['request_id']}"
        prior = SessionOccurrence.objects.filter(creation_key=key).first()
        if prior is not None:
            return Response(admin_session_out(_reload(prior.pk)), status=200)
        teacher = User.objects.filter(pk=d["teacher"], role=Role.TEACHER, status=AccountStatus.ACTIVE).first()
        if teacher is None:
            raise _bad("teacher", "المعلم غير موجود أو غير نشط.")
        students = S.eligible_students(teacher, d["students"], by_admin=True)
        kind = d.get("kind") or ("group" if len(students) > 1 else "individual")
        S.check_kind(kind, len(students))
        _check_start(d["starts_at"])
        url, provider = _link(d["meeting_url"])
        start = d["starts_at"]
        try:
            with transaction.atomic():
                o = SessionOccurrence.objects.create(
                    teacher=teacher, starts_at=start, ends_at=start + timedelta(minutes=d["minutes"]), kind=kind,
                    capacity=len(students), status=SessionOccurrence.Status.SCHEDULED, topic=d["topic"], title=d["title"].strip(),
                    creation_key=key, meeting_url=url, meeting_provider=provider)
                for st in students:
                    if S.seat(o, st, f"asession-{o.pk}-{st.pk}") == "conflict":
                        raise ApiError("student_conflict", f"لدى {st.full_name} جلسة أخرى في هذا الوقت.", 409,
                                       {"students": [f"لدى {st.full_name} جلسة أخرى في هذا الوقت."]})
                for st in students:
                    after_commit(st, "booking_created", "تم حجز جلسة", local_when(o.starts_at, st.timezone), link="/sessions",
                                 dedupe=f"session:{o.pk}:{st.pk}", data={"occurrence": o.pk})
                after_commit(teacher, "session_created_by_admin", "أضافت الإدارة جلسة إلى جدولك",
                             f"{local_when(o.starts_at, teacher.timezone)} · {len(students)} طالب", link="/teacher/schedule",
                             dedupe=f"session:{o.pk}:created:teacher", data={"occurrence": o.pk})
        except IntegrityError as e:
            again = SessionOccurrence.objects.filter(creation_key=key).first()
            if again is not None:
                return Response(admin_session_out(_reload(again.pk)), status=200)
            if "teacher_no_overlapping_sessions" in str(e):
                raise ApiError("overlap", "لدى المعلم جلسة أخرى في هذا الوقت.", 409, {"starts_at": ["لدى المعلم جلسة أخرى في هذا الوقت."]}) from None
            raise
        audit("session.created_by_admin", actor=request.user, target=o, request=request, teacher=teacher.pk, students=[x.pk for x in students],
              kind=kind)
        return Response(admin_session_out(_reload(o.pk)), status=201)


class AdminSessionEdit(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "sessions.manage"

    def patch(self, request, pk):
        from apps.notifications.services import after_commit

        s = SessionEditIn(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if not d:
            raise _bad("starts_at", "لا يوجد ما يُعدَّل.")
        now = timezone.now()
        try:
            with transaction.atomic():
                o = SessionOccurrence.objects.select_for_update().select_related("teacher").filter(pk=pk).first()
                if o is None:
                    raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404)
                if o.status == SessionOccurrence.Status.CANCELLED:
                    raise ApiError("cancelled", "أُلغيت هذه الجلسة.", 409)
                if o.ends_at <= now:
                    raise ApiError("ended", "انتهت هذه الجلسة.", 409)
                old = {"starts_at": o.starts_at.isoformat(), "minutes": int((o.ends_at - o.starts_at).total_seconds() // 60)}
                moved = "starts_at" in d or "minutes" in d
                if moved:
                    if o.starts_at <= now:
                        raise ApiError("already_started", "لا يمكن تغيير موعد جلسة بدأت.", 409)
                    if hasattr(o, "google_event"):
                        raise ApiError("google_session", "هذه الجلسة مرتبطة بتقويم Google لدى المعلم؛ ألغِها وأنشئ غيرها، أو يعدّلها المعلم.", 409)
                    start = d.get("starts_at", o.starts_at)
                    if "starts_at" in d:
                        _check_start(start)
                    length = timedelta(minutes=d.get("minutes", old["minutes"]))
                    o.starts_at, o.ends_at = start, start + length
                    from .series import _clash

                    for b in o.bookings.filter(status=Booking.Status.CONFIRMED).select_related("student"):
                        if _clash(b.student, o):
                            raise ApiError("student_conflict", f"لدى {b.student.full_name} جلسة أخرى في هذا الوقت.", 409,
                                           {"starts_at": [f"لدى {b.student.full_name} جلسة أخرى في هذا الوقت."]})
                if "title" in d:
                    o.title = d["title"].strip()
                if "meeting_url" in d:
                    o.meeting_url, o.meeting_provider = _link(d["meeting_url"])
                o.save()
                if moved:
                    stamp = f"{o.starts_at:%Y%m%d%H%M}"
                    for b in o.bookings.filter(status=Booking.Status.CONFIRMED).select_related("student"):
                        after_commit(b.student, "session_rescheduled", "تغيّر موعد جلستك", local_when(o.starts_at, b.student.timezone),
                                     link="/sessions", dedupe=f"session:{o.pk}:moved:{stamp}:{b.student_id}", data={"occurrence": o.pk})
                    after_commit(o.teacher, "session_rescheduled", "غيّرت الإدارة موعد إحدى جلساتك", local_when(o.starts_at, o.teacher.timezone),
                                 link="/teacher/schedule", dedupe=f"session:{o.pk}:moved:{stamp}:teacher", data={"occurrence": o.pk})
        except IntegrityError as e:
            if "teacher_no_overlapping_sessions" in str(e):
                raise ApiError("overlap", "لدى المعلم جلسة أخرى في هذا الوقت.", 409, {"starts_at": ["لدى المعلم جلسة أخرى في هذا الوقت."]}) from None
            raise
        audit("session.edited_by_admin", actor=request.user, target=o, request=request, old=old,
              new={"starts_at": o.starts_at.isoformat(), "minutes": int((o.ends_at - o.starts_at).total_seconds() // 60)},
              link_changed="meeting_url" in d, title_changed="title" in d)
        return Response(admin_session_out(_reload(o.pk)))


# «السجل»: scheduling changes only (the full audit log stays in «سجل التدقيق» with audit.view).
LOG_PREFIXES = ("session.", "occurrence.", "booking.", "series.", "circle.", "excuse.", "admin.booking", "admin.session", "admin.circle")
LOG_LABELS = {
    "session.created": "إنشاء جلسة", "session.created_by_admin": "إنشاء جلسة (الإدارة)", "session.edited_by_admin": "تعديل جلسة (الإدارة)",
    "occurrence.closed": "إغلاق موعد", "booking.created": "حجز", "booking.cancelled": "إلغاء حجز", "booking.attendance": "تسجيل حضور",
    "booking.attendance_on_join": "حضور عند الانضمام", "booking.joined": "انضمام إلى جلسة", "series.created": "إنشاء جلسات أسبوعية",
    "excuse.created": "طلب اعتذار", "excuse.reviewed": "مراجعة اعتذار",
}
SAFE_KEYS = {"old", "new", "reason", "kind", "students", "value", "decision", "status", "booked", "count", "link_changed", "title_changed"}


class AdminCirclesLog(APIView):
    permission_classes = [IsAdminRole]
    admin_perm = "sessions.view"

    def get(self, request):
        from django.db.models import Q

        from apps.core.admin_views import _page
        from apps.core.models import AuditEvent

        q = Q()
        for p in LOG_PREFIXES:
            q |= Q(action__startswith=p)
        qs = AuditEvent.objects.filter(q).select_related("actor").order_by("-created_at", "-id")
        kind = request.query_params.get("action")
        if kind:
            qs = qs.filter(action__startswith=kind)
        return _page(self, request, qs, lambda e: {
            "id": e.id, "at": e.created_at.isoformat(), "action": e.action, "label": LOG_LABELS.get(e.action, e.action),
            "actor": e.actor.display_name if e.actor else None, "target": f"{e.target_type}:{e.target_id}",
            # An excuse's reason can be personal (health, family): never shown here.
            "data": {k: v for k, v in (e.data or {}).items() if k in SAFE_KEYS and not (k == "reason" and e.action.startswith("excuse."))}})


def urls():
    from django.urls import path

    return [
        path("admin/sessions", AdminSessionCreate.as_view()),
        path("admin/sessions/<int:pk>", AdminSessionEdit.as_view()),
        path("admin/circles/log", AdminCirclesLog.as_view()),
    ]
