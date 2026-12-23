from django.utils import timezone
from rest_framework import generics, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "kind", "title", "body", "link", "data", "read_at", "created_at"]


class NotificationList(generics.ListAPIView):
    """Newest first, paginated. `?unread=1` for unread only. Due session reminders are created on the way in."""

    serializer_class = NotificationSerializer

    def get_queryset(self):
        from .services import ensure_session_reminders

        ensure_session_reminders(self.request.user)
        qs = Notification.objects.filter(recipient=self.request.user).exclude(kind__startswith="adhkar_").order_by("-created_at", "-id")
        if self.request.query_params.get("unread") == "1":
            qs = qs.filter(read_at__isnull=True)
        return qs


class NotificationDetail(generics.RetrieveAPIView):
    """One of the caller's own notifications (a tapped phone notification opens it in the app)."""

    serializer_class = NotificationSerializer

    def get_queryset(self):
        return Notification.objects.filter(recipient=self.request.user)


class UnreadCount(APIView):
    def get(self, request):
        from .services import ensure_session_reminders

        ensure_session_reminders(request.user)
        _soon_tick()
        return Response({"unread": Notification.objects.filter(recipient=request.user, read_at__isnull=True).exclude(kind__startswith="adhkar_").count(),
                         "assignment_rev": assignment_rev(request.user)})


_soon_tick_after = 0.0   # this process tries the shared cache at most once a minute (M7)


def _soon_tick() -> None:
    """Safety net for the 15-minute session reminders (apps/scheduling/reminders.py): while anyone has HALQA open, the
    due reminders are checked at most once a minute (shared cache), so a missed T−15 alarm is caught before the start.
    Each process asks the shared cache (a database table when deployed) at most once a minute, not on every poll."""
    global _soon_tick_after
    import time

    from django.core.cache import cache

    if time.monotonic() < _soon_tick_after:
        return
    _soon_tick_after = time.monotonic() + 60
    if cache.add("session_soon_tick", 1, 60):
        try:
            from apps.scheduling.reminders import send_due

            send_due()
        except Exception:  # noqa: BLE001 — never break the unread count
            import logging

            logging.getLogger(__name__).exception("session_soon_tick_failed")


def assignment_rev(user) -> str:
    """Changes whenever this account's teacher↔student links change (a reassignment, an end). The app polls it with
    the unread count (and right after a push arrives) and reloads its data when it moves."""
    from django.db.models import Max, Q

    from apps.accounts.models import TeacherAssignment

    from apps.scheduling.models import Booking

    r = TeacherAssignment.objects.filter(Q(student=user) | Q(teacher=user)).aggregate(m=Max("updated_at"), n=Max("id"))
    # …and whenever the student's session participation changes (added to or removed from a session or a weekly
    # series, owner request 16 Nov 2026), so the dashboard shows it at once.
    b = Booking.objects.filter(student=user).aggregate(m=Max("updated_at"), n=Max("id")) if user.role == "student" else {"m": None, "n": None}
    return f"{r['n'] or 0}:{r['m'].isoformat() if r['m'] else ''}:{b['n'] or 0}:{b['m'].isoformat() if b['m'] else ''}"


class NotificationRead(APIView):
    def post(self, request):
        ids = request.data.get("ids")
        qs = Notification.objects.filter(recipient=request.user, read_at__isnull=True)
        if isinstance(ids, list):
            qs = qs.filter(pk__in=[i for i in ids if isinstance(i, int)])
        return Response({"updated": qs.update(read_at=timezone.now())})


# ---- Web Push devices (pack prompt 18) ---------------------------------------------------
from django.conf import settings  # noqa: E402

from apps.core.exceptions import ApiError  # noqa: E402

from . import push  # noqa: E402
from .models import PushSubscription  # noqa: E402


class PushConfig(APIView):
    """Whether push is ready on this server, the public key browsers need (the only key ever sent), and whether THIS
    device (`?endpoint=`) is registered and active for this account."""

    def get(self, request):
        endpoint = request.query_params.get("endpoint", "")
        mine = PushSubscription.objects.filter(user=request.user, endpoint=endpoint).first() if endpoint else None
        ready = push.configured()
        return Response({"enabled": ready, "status": push.readiness(), "public_key": settings.VAPID_PUBLIC_KEY if ready else None,
                         "this_device": bool(mine and mine.active), "this_device_inactive": bool(mine and not mine.active),
                         "devices": PushSubscription.objects.filter(user=request.user, active=True).count()})


def allowed_push_endpoint(ep: str) -> bool:
    """An https URL on one of PUSH_ALLOWED_HOSTS (default port only): the server only ever POSTs to real push
    services, never to an address a user typed (M4)."""
    from urllib.parse import urlsplit

    try:
        u = urlsplit(ep)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return False
    if u.scheme != "https" or not host or port not in (None, 443):
        return False
    for allowed in settings.PUSH_ALLOWED_HOSTS:
        if allowed.startswith("*.") and host.endswith(allowed[1:]) and host != allowed[2:]:
            return True
        if host == allowed:
            return True
    return False


def portal_of(request) -> str:
    """Which of this browser's two push registrations a request is about: the admin portal's, or the app's."""
    from apps.accounts.authentication import is_admin_portal

    return PushSubscription.Portal.ADMIN if is_admin_portal(request) else PushSubscription.Portal.APP


class PushSubscriptions(APIView):
    throttle_scope = "push_subscribe"

    def post(self, request):
        from apps.accounts.social import current_session

        if not push.configured():
            raise ApiError("push_not_configured", "إشعارات الجوال غير مفعّلة على الخادم بعد.", 503)
        ep = str(request.data.get("endpoint", ""))
        keys = request.data.get("keys") or {}
        if not ep.startswith("https://") or len(ep) > 1000 or not keys.get("p256dh") or not keys.get("auth"):
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"endpoint": ["اشتراك غير صالح."]})
        if not allowed_push_endpoint(ep):
            msg = "خدمة الإشعارات في هذا المتصفح غير مدعومة. استخدم Chrome أو Edge أو Firefox أو Safari."
            raise ApiError("push_service_not_allowed", msg, 400, {"endpoint": [msg]})
        # At most PUSH_MAX_DEVICES_PER_USER active devices (M4): a new one switches off the one used longest ago (last
        # successful push, else when it was registered). Switched off, not deleted: it comes back if that browser
        # registers again. Re-registering a device the account already has switches nothing off.
        from django.db.models.functions import Coalesce

        others = PushSubscription.objects.filter(user=request.user, active=True).exclude(endpoint=ep)
        extra = others.count() - (settings.PUSH_MAX_DEVICES_PER_USER - 1)
        if extra > 0:
            oldest = list(others.annotate(used=Coalesce("last_success_at", "created_at")).order_by("used", "pk")
                          .values_list("pk", flat=True)[:extra])
            PushSubscription.objects.filter(pk__in=oldest).update(active=False, last_failure="replaced")
        device = str(request.headers.get("User-Agent", ""))[:120]
        # An endpoint belongs to one browser. The app and the admin portal each keep their own registration of it, so
        # the owner's phone gets both (models.PushSubscription). Within the same portal, if another account used it on
        # a shared device, it moves to this one. (Re)registering switches the device back on.
        PushSubscription.objects.update_or_create(endpoint=ep, portal=portal_of(request), defaults={
            "user": request.user, "p256dh": str(keys["p256dh"])[:200], "auth": str(keys["auth"])[:100], "device": device, "failures": 0,
            "active": True, "last_failure": "", "last_failure_at": None,
            "login_session": current_session(request)})
        return Response({"subscribed": True}, status=201)

    def delete(self, request):
        """Opt out on this device, for this portal only. `shared`: the other portal still uses this browser's
        subscription, so the app must NOT unsubscribe the browser (that would silence the other one too)."""
        ep = str(request.data.get("endpoint", ""))
        portal = portal_of(request)
        n, _ = PushSubscription.objects.filter(user=request.user, endpoint=ep, portal=portal).delete()
        shared = bool(ep) and PushSubscription.objects.filter(endpoint=ep).exclude(portal=portal).exists()
        return Response({"removed": n, "shared": shared})


# ---- admin diagnostics («الإشعارات على الأجهزة» in a person's record) -------------------------------------------
from apps.accounts.permissions import IsAdminRole  # noqa: E402
from apps.core.audit import audit  # noqa: E402

TEST_PER_TARGET_SECONDS = 60
TEST_PER_ADMIN = (10, 3600)  # at most 10 test notifications per admin per hour


def _person(pk):
    from apps.accounts.models import User

    u = User.objects.filter(pk=pk).exclude(status="deleted").first()
    if u is None:
        raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404)
    return u


def device_out(s: PushSubscription) -> dict:
    """Operational facts only: never the endpoint, the p256dh/auth keys or the full user agent."""
    return {"id": s.pk, "active": s.active, "family": push.device_family(s.device), "created_at": s.created_at.isoformat(),
            "last_success_at": s.last_success_at.isoformat() if s.last_success_at else None,
            "last_failure": s.last_failure, "last_failure_at": s.last_failure_at.isoformat() if s.last_failure_at else None}


class AdminPushDevices(APIView):
    """GET: the person's registered devices (safe diagnostics) and whether push is ready on the server."""

    permission_classes = [IsAdminRole]
    admin_perm = "notifications.send"

    def get(self, request, pk):
        u = _person(pk)
        return Response({"status": push.readiness(),
                         "results": [device_out(s) for s in PushSubscription.objects.filter(user=u).order_by("-created_at")]})


class AdminPushTest(APIView):
    """POST: «إرسال إشعار تجريبي» — the fixed test text («الحلقة» / «هذا إشعار تجريبي…») to the person's ACTIVE devices.
    No payload is accepted. Rate limited per person and per admin; audited (counts only)."""

    permission_classes = [IsAdminRole]
    admin_perm = "notifications.send"

    def post(self, request, pk):
        from django.core.cache import cache

        u = _person(pk)
        if not push.configured():
            raise ApiError("push_not_configured", "إشعارات الجوال غير جاهزة على الخادم.", 503)
        if not cache.add(f"pushtest:t:{u.pk}", 1, TEST_PER_TARGET_SECONDS):
            raise ApiError("throttled", "أُرسل إشعار تجريبي لهذا المستخدم قبل قليل. انتظر دقيقة ثم أعد المحاولة.", 429)
        key = f"pushtest:a:{request.user.pk}"
        cache.add(key, 0, TEST_PER_ADMIN[1])
        if cache.incr(key) > TEST_PER_ADMIN[0]:
            raise ApiError("throttled", "تجاوزت حد الإشعارات التجريبية لهذه الساعة.", 429)
        r = push.send_test(u)
        audit("admin.push_test", actor=request.user, target=u, request=request, devices=r["devices"], sent=r["sent"], failed=r["failed"])
        if r["devices"] == 0:
            msg = "لا توجد أجهزة مفعّل عليها الإشعارات لهذا المستخدم."
        elif r["sent"] == 0:
            msg = "تعذّر إرسال الإشعار إلى أجهزة هذا المستخدم. راجع حالة الأجهزة أدناه."
        else:
            # Accepted by the push service (Google, Mozilla, Apple), not proof it was shown: the phone decides that.
            n = "جهاز واحد" if r["sent"] == 1 else f"{r['sent']} أجهزة"
            msg = (f"قبلت خدمة الإشعارات الإرسال إلى {n}. تأكد من ظهوره على الهاتف: "
                   "الخادم لا يستطيع تأكيد العرض (يتحكم فيه الجهاز وإعدادات الإشعارات وتوفير البطارية).")
        return Response({**r, "message": msg})


# ---- Daily Quran reminders «تذكيرات القرآن الكريم» (students) -------------------------------------------------------
class ReminderIn(serializers.Serializer):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        from .models import ReminderSettings

        for k in ReminderSettings.KINDS:
            self.fields[f"{k}_on"] = serializers.BooleanField(required=False)
            self.fields[f"{k}_hour"] = serializers.IntegerField(required=False, min_value=0, max_value=23)
        self.fields["quiet_start"] = serializers.IntegerField(required=False, min_value=0, max_value=23)
        self.fields["quiet_end"] = serializers.IntegerField(required=False, min_value=0, max_value=23)


def reminders_out(s, user) -> dict:
    return {**{f: getattr(s, f) for k in s.KINDS for f in (f"{k}_on", f"{k}_hour")},
            "quiet_start": s.quiet_start, "quiet_end": s.quiet_end, "timezone": user.timezone or "Africa/Cairo",
            "enabled": (user.notify_prefs or {}).get("reminders", True) is not False}


class MyReminders(APIView):
    """GET/PUT the signed-in student's reminder hours (their own time zone) and quiet hours. A reminder hour inside
    the quiet hours is refused (it would never be sent). The category on/off is `notify_prefs.reminders` (PATCH me)."""

    def get_permissions(self):
        from apps.accounts.permissions import IsStudent

        return [IsStudent()]

    def get(self, request):
        from .reminders import settings_for

        return Response(reminders_out(settings_for(request.user), request.user))

    def put(self, request):
        from .models import ReminderSettings

        s = ReminderIn(data=request.data)
        s.is_valid(raise_exception=True)
        obj, _ = ReminderSettings.objects.get_or_create(user=request.user)
        for k, v in s.validated_data.items():
            setattr(obj, k, v)
        bad = {f"{k}_hour": ["هذا الوقت ضمن ساعات الهدوء؛ لن يصلك فيه تذكير. اختر وقتًا آخر أو عدّل ساعات الهدوء."]
               for k in obj.KINDS if getattr(obj, f"{k}_on") and obj.in_quiet(getattr(obj, f"{k}_hour"))}
        if bad:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, bad)
        obj.save()
        return Response(reminders_out(obj, request.user))


# ---- this device («حسابي ← الإشعارات»: حالة الإشعارات على هذا الجهاز) -------------------------------------------
SELF_TEST_SECONDS = 60
SELF_TEST_PER_HOUR = 5


class PushStatus(APIView):
    """GET ?endpoint=: the signed-in account's own push diagnostics for THIS device: server readiness, whether the
    server has this subscription (and its last delivery/failure), the account's devices, the reminder preference, time
    zone and the last daily reminder sent. Never keys or endpoints."""

    def get(self, request):
        from .reminders import settings_for

        u = request.user
        ep = request.query_params.get("endpoint", "")
        mine = PushSubscription.objects.filter(user=u, endpoint=ep).first() if ep else None
        last = (Notification.objects.filter(recipient=u, kind__startswith="reminder_").order_by("-created_at").first())
        s = settings_for(u) if u.role == "student" else None
        return Response({
            "server": push.readiness(),
            "this_device": None if mine is None else {"active": mine.active, "last_success_at": mine.last_success_at,
                                                     "last_failure": mine.last_failure, "last_failure_at": mine.last_failure_at,
                                                     "last_receipt_at": mine.last_receipt_at, "last_receipt": mine.last_receipt},
            "devices": PushSubscription.objects.filter(user=u, active=True).count(),
            "prefs": {k: (u.notify_prefs or {}).get(k, True) is not False for k in push.PREF_KEYS},
            "timezone": u.timezone,
            "reminders": None if s is None else {k: {"on": getattr(s, f"{k}_on"), "hour": getattr(s, f"{k}_hour")} for k in s.KINDS}
            | {"quiet": [s.quiet_start, s.quiet_end]},
            "last_reminder": None if last is None else {"kind": last.kind, "at": last.created_at},
        })


class PushSelfTest(APIView):
    """POST {endpoint?}: «إرسال إشعار تجريبي» to the signed-in account's own devices (this device first when given).
    Fixed text only; rate limited (1 per minute, 5 per hour). `sent` means the push service ACCEPTED it — whether the
    phone shows it is up to the phone."""

    def post(self, request):
        from django.core.cache import cache

        u = request.user
        if not push.configured():
            raise ApiError("push_not_configured", "إشعارات الجوال غير جاهزة على الخادم.", 503)
        if not cache.add(f"pushself:m:{u.pk}", 1, SELF_TEST_SECONDS):
            raise ApiError("throttled", "أُرسل إشعار تجريبي قبل قليل. انتظر دقيقة ثم أعد المحاولة.", 429)
        key = f"pushself:h:{u.pk}"
        cache.add(key, 0, 3600)
        if cache.incr(key) > SELF_TEST_PER_HOUR:
            raise ApiError("throttled", "تجاوزت حد الإشعارات التجريبية لهذه الساعة.", 429)
        ep = str(request.data.get("endpoint", "") or "")
        subs = list(PushSubscription.objects.filter(user=u, active=True))
        here = next((x for x in subs if ep and x.endpoint == ep), None)
        results = [(x is here, *push.send_one(x, push.TEST, kind="test")) for x in subs]
        this_ok = any(h and ok for h, ok, _ in results)
        sent = sum(1 for _, ok, _ in results if ok)
        failed = sorted({c for _, ok, c in results if not ok})
        audit("push.self_test", actor=u, target=u, request=request, devices=len(subs), sent=sent, failed=failed, this_device=bool(here))
        if not subs:
            msg = "لا يوجد جهاز مسجّل لهذا الحساب. اضغط «ربط الجهاز بالإشعارات» أولًا."
        elif ep and here is None:
            msg = "هذا الجهاز غير مسجّل لهذا الحساب، فلم يُرسل إليه. اضغط «ربط الجهاز بالإشعارات»."
        elif ep and not this_ok:
            msg = "رفضت خدمة الإشعارات الإرسال إلى هذا الجهاز. اضغط «ربط الجهاز بالإشعارات» ثم أعد المحاولة."
        else:
            msg = ("قبلت خدمة الإشعارات الإرسال. إن لم يظهر الإشعار خلال دقيقة فالسبب من إعدادات الهاتف: "
                   "الإشعارات أو توفير البطارية للحلقة أو Chrome.")
        return Response({"devices": len(subs), "sent": sent, "failed": failed, "this_device": bool(here), "this_device_sent": this_ok,
                         "message": msg})



class PushReceipt(APIView):
    """POST {r, ok, shown, error}: the phone's service worker reports that a push ARRIVED and whether the notification
    was displayed. No session is needed (a service worker may run with the app closed and signed out): the signed token
    from the push payload names the device. Stores only a time and a short outcome on that device's row."""

    authentication_classes: list = []
    permission_classes: list = []
    throttle_scope = "push_receipt"

    def post(self, request):
        import re

        sid = push.receipt_sub(request.data.get("r", ""))
        if sid is None:
            return Response(status=204)  # nothing to say to a forged or expired token
        if request.data.get("ok") is True:
            out = "shown" if request.data.get("shown") is not False else "not_listed"
        else:
            out = "error:" + re.sub(r"[^A-Za-z0-9_ .:-]", "", str(request.data.get("error", "")))[:40]
        PushSubscription.objects.filter(pk=sid).update(last_receipt_at=timezone.now(), last_receipt=out)
        push.log.info("push_receipt", extra={"outcome": out.split(":")[0]})
        return Response(status=204)


class PushRotate(APIView):
    """POST {old: {endpoint, keys}, new: {endpoint, keys}} from the phone's service worker when the browser replaced
    the push subscription by itself (`pushsubscriptionchange`), possibly with the app closed and no session. The old
    subscription's endpoint AND its keys must match a stored device (proof that the caller held it); that device row
    is moved to the new subscription for the same account. Never creates a device; unknown or mismatched: no change."""

    authentication_classes: list = []
    permission_classes: list = []
    throttle_scope = "push_receipt"

    def post(self, request):
        d = request.data if isinstance(request.data, dict) else {}
        old, new = d.get("old") or {}, d.get("new") or {}
        ok, nk = old.get("keys") or {}, new.get("keys") or {}
        ep = str(new.get("endpoint", ""))
        # Same host allowlist as a new registration (M4): rotation must not point a device at an arbitrary URL.
        if not (allowed_push_endpoint(ep) and len(ep) <= 1000 and nk.get("p256dh") and nk.get("auth")):
            return Response(status=204)
        # The browser's one subscription may be registered for the app and for the admin portal: both move.
        rows = list(PushSubscription.objects.filter(endpoint=str(old.get("endpoint", "")), p256dh=str(ok.get("p256dh", "")),
                                                    auth=str(ok.get("auth", ""))))
        for row in rows:
            if row.endpoint != ep and PushSubscription.objects.filter(endpoint=ep, portal=row.portal).exists():
                continue
            fields = {"endpoint": ep, "p256dh": str(nk["p256dh"])[:200], "auth": str(nk["auth"])[:100]}
            # A device the cap switched off ("replaced") stays off: rotation must not bring the account over
            # PUSH_MAX_DEVICES_PER_USER. It comes back only through a new registration, which applies the cap.
            if row.last_failure != "replaced":
                fields.update(active=True, failures=0, last_failure="", last_failure_at=None)
            PushSubscription.objects.filter(pk=row.pk).update(**fields)
            push.log.info("push_subscription_rotated", extra={"family": push.device_family(row.device)})
        return Response(status=204)



class InternalPushDispatch(APIView):
    """POST {"ids": [...]}, called by Cloud Tasks (dispatch.enqueue) with the shared secret header X-Halqa-Task: sends
    the pushes of those pending notices within dispatch.BUDGET_SECONDS and re-enqueues the rest (H2). Each notice is
    claimed first, so a retried task sends nothing twice. No user session involved."""

    authentication_classes: list = []
    permission_classes: list = []
    throttle_classes: list = []

    def post(self, request):
        import hmac

        from . import dispatch

        secret = getattr(settings, "REMINDER_TASKS_SECRET", "")
        given = request.headers.get("X-Halqa-Task", "")
        if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
            raise ApiError("not_found", "العنصر المطلوب غير موجود.", 404)
        raw = request.data.get("ids") if isinstance(request.data, dict) else None
        ids = [int(x) for x in (raw if isinstance(raw, list) else []) if isinstance(x, int) and not isinstance(x, bool) and x > 0]
        ids = ids[:dispatch.CHUNK]
        left = dispatch.deliver_ids(ids, budget=dispatch.BUDGET_SECONDS)
        if left and not dispatch.enqueue(left):
            pass  # still `pending`: the hourly push_retry job sends them
        return Response({"processed": len(ids) - len(left), "remaining": len(left)})
