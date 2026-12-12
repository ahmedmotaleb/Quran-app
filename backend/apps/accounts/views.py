import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login, logout, password_validation, update_session_auth_hash
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Count, F, Prefetch, Q
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils.decorators import method_decorator
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import ApiError
from apps.core.models import AppSettings

from . import totp
from .authentication import BearerTokenAuthentication
from .models import (
    AccountStatus, AuthToken, GuardianLink, Invitation, LinkStatus, Role, StudentProfile, TeacherAssignment, TeacherProfile, User,
)
from .permissions import IsAdminRole, IsLearningUser, IsParent, IsStudent, IsTeacher, assigned_student_ids, linked_child_ids
from .serializers import (
    AcceptInvitationSerializer, AdminCreateUserSerializer, AdminUserSerializer, AdminUserUpdateSerializer, GuardianLinkSerializer,
    LoginSerializer, MeSerializer, OnboardingSerializer, RegisterSerializer, StatusChangeSerializer, TeacherAssignmentSerializer,
    TeacherPublicSerializer, TeacherStudentSerializer, arabic_password_error,
)

log = logging.getLogger(__name__)


# ---- what each admin people endpoint needs (admin_access.py) ---------------------------------------
def _people_perm(view, request):
    """Listing people: students need users.view, teachers teachers.view, parents parents.view; creating needs
    users.create (teachers are invited, see invitations.py)."""
    from .admin_access import people_view_perm

    if request.method == "POST":
        return "users.create"
    return people_view_perm(request.query_params.get("role"))


def _person_perm(view, request):
    from .admin_access import people_view_perm

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        return "users.edit"
    u = User.objects.filter(pk=view.kwargs.get("pk")).only("role").first()
    return people_view_perm(u.role if u else None)


def _status_perm(view, request):
    return "users.archive" if str(request.data.get("status", "")) == AccountStatus.ARCHIVED else "users.suspend"

BAD_CREDENTIALS_MESSAGE = "البريد أو رقم الهاتف أو كلمة المرور غير صحيحة."
# Shown under the error for every failure (the same for every account, so it never tells whether an address exists):
# the commonest "my password is right" cause is an account that never had a password (audit B1).
LOGIN_HINT = ("إن أنشأت حسابك بـ Google أو Apple أو Microsoft فاستخدم الزر نفسه، وإن أنشأته الإدارة لك ولم تعيّن كلمة "
              "مرور بعد فاستخدم «نسيت كلمة المرور».")
BAD_CREDENTIALS = ApiError("bad_credentials", BAD_CREDENTIALS_MESSAGE, 400, extra={"hint": LOGIN_HINT})


def _resolve_identifier(ident: str) -> tuple[str, str]:
    """(email to authenticate, lockout key). An email is used as typed (lowercase); a phone number counts only when it
    is verified on an account, and then signs in that account. The lockout key is the account's email whenever the
    identifier names an account, so switching between email and phone never resets the failure count."""
    from . import phones

    from .backends import normalize_email

    ident = ident.strip()
    if "@" in ident:
        e = normalize_email(ident)
        return e, e
    phone = phones.normalize(ident)
    if not phone:
        return "", "invalid:" + ident.lower()[:64]
    u = User.objects.filter(phone_e164=phone, phone_verified_at__isnull=False).only("email").first()
    return (u.email, u.email) if u else ("", "phone:" + phone)
LOCKED = ApiError("account_locked", "محاولات دخول كثيرة غير ناجحة. انتظر ربع ساعة ثم حاول مجددًا أو أعد تعيين كلمة المرور.", 429)


def _lock_key(email: str) -> str:
    import hashlib

    return "login-fail:" + hashlib.sha256(email.encode()).hexdigest()[:32]  # no address stored (LoginFailure.key)


def _client_ip(request) -> str:
    from rest_framework.throttling import BaseThrottle

    return BaseThrottle().get_ident(request) or ""  # honours NUM_PROXIES, like the rate limits


def _pair_key(email: str, request) -> str:
    """This account from this network address (audit C2): a stranger's guesses lock only their own address."""
    import hashlib

    return _lock_key(email) + ":" + hashlib.sha256(_client_ip(request).encode()).hexdigest()[:16]


def _lock_rules(email: str, request) -> list[tuple[str, int]]:
    """(key, limit) pairs: the account from this address, and the account from anywhere (a spread-out attack)."""
    rules = [(_lock_key(email), settings.LOGIN_LOCKOUT_GLOBAL_FAILURES)]
    if request is not None:
        rules.insert(0, (_pair_key(email, request), settings.LOGIN_LOCKOUT_FAILURES))
    return rules


def _locked(email: str, request=None) -> bool:
    from .models import LoginFailure

    now = timezone.now()
    return any(LoginFailure.objects.filter(key=k, failures__gte=limit, expires_at__gt=now).exists()
               for k, limit in _lock_rules(email, request))


def _clear_failures(email: str) -> None:
    """A successful sign-in or a password reset ends every lock on the account, from every address."""
    from .models import LoginFailure

    LoginFailure.objects.filter(key__startswith=_lock_key(email)).delete()


def _bump(key: str, limit: int) -> int:
    """One atomic upsert in PostgreSQL: concurrent failures on any worker or instance are all counted. Failures count
    within LOGIN_LOCKOUT_MINUTES of the first; the one that reaches the limit locks for a full LOGIN_LOCKOUT_MINUTES."""
    from django.db import connection

    from .models import LoginFailure

    now = timezone.now()
    until = now + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
    t = connection.ops.quote_name(LoginFailure._meta.db_table)
    with connection.cursor() as c:
        c.execute(
            f"""INSERT INTO {t} (key, failures, expires_at) VALUES (%(k)s, 1, %(until)s)
                ON CONFLICT (key) DO UPDATE SET
                  failures = CASE WHEN {t}.expires_at <= %(now)s THEN 1 ELSE {t}.failures + 1 END,
                  expires_at = CASE WHEN {t}.expires_at <= %(now)s THEN EXCLUDED.expires_at
                                    WHEN {t}.failures + 1 = %(limit)s THEN EXCLUDED.expires_at
                                    ELSE {t}.expires_at END
                RETURNING failures""",
            {"k": key, "now": now, "until": until, "limit": limit},
        )
        return c.fetchone()[0]


def _record_failure(email: str, request=None) -> None:
    """Counts a failed sign-in (or authenticator code) for the account from this address and from anywhere."""
    from .models import LoginFailure

    locked = False
    for key, limit in _lock_rules(email, request):
        locked |= _bump(key, limit) == limit
    # Rows of windows that ended a day ago are of no further use (indexed; failed sign-ins are rate limited per IP).
    LoginFailure.objects.filter(expires_at__lt=timezone.now() - timedelta(days=1)).delete()
    if locked:
        audit("auth.locked", email_domain=email.split("@")[-1] if "@" in email else "", minutes=settings.LOGIN_LOCKOUT_MINUTES)
        log.warning("auth_locked", extra={"minutes": settings.LOGIN_LOCKOUT_MINUTES})


def _failure_reason(email: str, password: str) -> str:
    """Why a sign-in failed, for the server log only (audit B5). Never the address, the password or a hash."""
    if not email:
        return "unknown_identifier"
    u = User.objects.filter(email__iexact=email).only("password", "is_active", "status").first()
    if u is None:
        return "unknown_account"
    if u.status == AccountStatus.DELETED:
        return "deleted"
    if not u.has_usable_password():
        return "no_password"  # admin-created, imported, or Google/Apple/Microsoft-only: «نسيت كلمة المرور» sets one
    if u.is_active:
        # No second hash for an open account: a wrong password must take as long as an unknown address.
        return "bad_password"
    return "inactive" if u.check_password(password) else "bad_password"


def _session_payload(request, user, client: str, device: str, method: str = "password"):
    from .social import record_session

    data = {"user": MeSerializer(user).data}
    if client == "native":
        tok, raw = AuthToken.issue(user, device=device)
        data["token"] = raw  # shown once; the app keeps it in protected device storage
        record_session(request, user, method=method, token=tok)
    else:
        login(request, user, backend="apps.accounts.backends.EmailBackend")
        record_session(request, user, method=method)   # «الأجهزة المسجّلة»
    return data


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(APIView):
    """Sets the CSRF cookie for the web app before its first POST."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        # Also returned in the body: a web app on another origin cannot read the API's cookie.
        return Response({"csrfToken": get_token(request)})


class RegisterView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        if not AppSettings.load().open_signup:
            raise ApiError("signup_closed", "التسجيل العام مغلق حاليًا. تواصل مع إدارة الحلقة.", 403)
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        with transaction.atomic():
            user = User.objects.create_user(d["email"], d["password"], full_name=d["full_name"], role=Role.STUDENT, timezone=d["timezone"],
                                            gender=d["gender"])
            StudentProfile.objects.create(user=user)
            audit("user.registered", actor=user, target=user, request=request)
            from .social import registered

            registered(user)
        client = request.data.get("client", "web")
        return Response(_session_payload(request, user, client, request.data.get("device", "")), status=status.HTTP_201_CREATED)


WRONG_ROLE = {
    ("teacher", Role.STUDENT): "هذا الحساب لا يملك صلاحية المعلم؛ إنه حساب طالب. اختر «طالب» ثم سجّل الدخول.",
    ("teacher", Role.PARENT): "هذا الحساب لا يملك صلاحية المعلم؛ إنه حساب ولي أمر. اختر «ولي أمر» ثم سجّل الدخول.",
    ("student", Role.TEACHER): "هذا حساب معلم. اختر «معلم» ثم سجّل الدخول.",
    ("student", Role.PARENT): "هذا حساب ولي أمر. اختر «ولي أمر» ثم سجّل الدخول.",
}


class _BaseLogin(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_scope = "login"  # flood guard on every request; failed attempts have their own limit (throttles.py)
    portal = "learning"

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle

        from .throttles import LoginFailureThrottle

        return [ScopedRateThrottle(), LoginFailureThrottle()]

    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        email, lock = _resolve_identifier(d["identifier"])
        via = "email" if "@" in d["identifier"] else "phone"
        if _locked(lock, request):
            log.warning("login_failed", extra={"portal": self.portal, "via": via, "reason": "locked"})
            raise LOCKED
        # Unknown identifiers still run the password hasher (same timing as a wrong password).
        user = authenticate(request, username=email or "unknown@account.invalid", password=d["password"])
        if user is None:
            reason = _failure_reason(email, d["password"])
            if reason == "inactive":
                # The right password for a closed account: say so instead of "wrong password" (audit B3).
                log.warning("login_failed", extra={"portal": self.portal, "via": via, "reason": reason})
                audit("auth.login_failed", request=request, email_domain=email.split("@")[-1], via=via, portal=self.portal, reason=reason)
                raise ApiError("account_closed", "هذا الحساب مغلق. تواصل مع إدارة الحلقة.", 403)
            audit("auth.login_failed", request=request, email_domain=email.split("@")[-1] if email else "", via=via, portal=self.portal,
                  reason=reason)
            log.warning("login_failed", extra={"portal": self.portal, "via": via, "reason": reason})
            _record_failure(lock, request)
            from .throttles import LoginFailureThrottle

            LoginFailureThrottle.record(request)
            raise BAD_CREDENTIALS
        if user.status in (AccountStatus.SUSPENDED, AccountStatus.ARCHIVED):
            log.warning("login_refused", extra={"portal": self.portal, "via": via, "reason": user.status})
            raise ApiError("account_suspended", "تم إيقاف هذا الحساب. تواصل مع إدارة الحلقة.", 403)
        if user.status == AccountStatus.DELETED:
            log.warning("login_refused", extra={"portal": self.portal, "via": via, "reason": "deleted"})
            raise ApiError("account_closed", "هذا الحساب مغلق. تواصل مع إدارة الحلقة.", 403)
        if not user.can_sign_in:
            log.warning("login_refused", extra={"portal": self.portal, "via": via, "reason": "pending"})
            raise ApiError("account_pending", "حسابك بانتظار اعتماد الإدارة.", 403)
        self.check_portal(user, d)
        _clear_failures(lock)
        audit("auth.login", actor=user, target=user, request=request, client=d["client"], portal=self.portal, via=via)
        if self.portal == "admin" and d["client"] != "native":
            # The portal's own session: signing in here never replaces a learner's session on the same device.
            from .authentication import start_admin_session

            resp = Response({"user": MeSerializer(user).data})
            start_admin_session(request, resp, user)
            if getattr(self, "remember_device", False):
                from . import trusted

                d = trusted.remember(request, resp, user)
                resp.data["trusted_device"] = {"expires_at": d.expires_at.isoformat(), "days": trusted.TRUST_DAYS}
            if getattr(self, "used_trusted_device", False):
                resp.data["used_trusted_device"] = True
            return resp
        return Response(_session_payload(request, user, d["client"], d["device"]))

    def check_portal(self, user, d):
        if user.role == Role.ADMIN:
            raise ApiError("admin_portal_only", "حساب الإدارة يدخل من بوابة الإدارة المنفصلة.", 403)
        want = d.get("role")
        if want and user.role != want:
            # Chose «معلم» with a student/parent account (or «طالب» with a teacher/parent account): no session, a clear
            # answer. The role always comes from the account; the choice can never grant teacher access.
            audit("auth.login_wrong_role", actor=user, target=user, request=self.request, chosen=want, role=user.role)
            raise ApiError("wrong_role", WRONG_ROLE.get((want, user.role), "نوع الحساب لا يطابق اختيارك."), 403, {"role": [user.role]})


class LoginView(_BaseLogin):
    portal = "learning"


class AdminLoginView(_BaseLogin):
    portal = "admin"

    def check_portal(self, user, d):
        from .admin_access import has_admin_access, is_teacher_admin

        if not has_admin_access(user):
            raise ApiError("not_admin", "هذا الحساب لا يملك صلاحية الدخول إلى لوحة الإدارة.", 403)
        if is_teacher_admin(user) and d["client"] == "native":
            # A teacher's admin access lives only in the portal's own web session (never in an app token).
            raise ApiError("not_admin", "ادخل لوحة الإدارة من المتصفح.", 403)
        if user.mfa_enabled and not d["otp"] and d["client"] != "native":
            from . import trusted

            device = trusted.trusted(self.request, user)
            if device is not None:  # a device the admin chose to trust: the password alone is enough
                trusted.use(self.request, device)
                self.used_trusted_device = True
                return
        if user.mfa_enabled and not totp.verify(user.mfa_secret, d["otp"]):
            if d["otp"]:
                audit("auth.mfa_failed", actor=user, target=user, request=self.request, portal="admin")
                log.warning("mfa_failed", extra={"portal": "admin"})
                _record_failure(user.email, self.request)
            raise ApiError("mfa_required" if not d["otp"] else "mfa_invalid",
                           "أدخل رمز التحقق من تطبيق المصادقة." if not d["otp"] else "رمز التحقق غير صحيح.", 401)
        self.remember_device = bool(user.mfa_enabled and d["trust_device"] and d["client"] != "native")


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        # This device's phone notifications end with the session (a shared phone must not keep receiving them).
        ep = str(request.data.get("push_endpoint", "") or "") if hasattr(request, "data") else ""
        if ep:
            from apps.notifications.models import PushSubscription

            PushSubscription.objects.filter(user=request.user, endpoint=ep).delete()
        from .social import current_session

        cur = current_session(request)
        if cur is not None:
            cur.ended_at = timezone.now()
            cur.save(update_fields=["ended_at"])
        if isinstance(request.auth, AuthToken):
            AuthToken.objects.filter(pk=request.auth.pk).update(revoked_at=timezone.now())
        from .authentication import end_admin_session, is_admin_portal

        resp = Response(status=status.HTTP_204_NO_CONTENT)
        if is_admin_portal(request._request):
            end_admin_session(request, resp)  # the learner session on this device stays signed in
        else:
            logout(request)
        return resp


class MeView(generics.RetrieveUpdateAPIView):
    serializer_class = MeSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user


class PhoneStartView(APIView):
    """«تأكيد رقم الهاتف»: send a one-time code to a number (any signed-in account; admins too)."""

    permission_classes = [IsAuthenticated]
    throttle_scope = "phone"

    def post(self, request):
        from . import phones

        return Response(phones.start(request.user, request.data.get("phone", ""), request))


class PhoneConfirmView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "phone"

    def post(self, request):
        from . import phones

        return Response(MeSerializer(phones.confirm(request.user, request.data.get("code", ""), request)).data)


class OnboardingView(APIView):
    permission_classes = [IsStudent]

    def put(self, request):
        profile, _ = StudentProfile.objects.get_or_create(user=request.user)
        s = OnboardingSerializer(profile, data=request.data)
        s.is_valid(raise_exception=True)
        s.save()
        return Response(MeSerializer(request.user).data)


def password_link(user) -> str:
    """One-use link (expires after PASSWORD_RESET_TIMEOUT) to set a password; used by recovery and admin onboarding."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    # `next=parent|teacher` only picks the sign-in screen shown afterwards; the role always comes from the server.
    nxt = {Role.PARENT: "&next=parent", Role.TEACHER: "&next=teacher"}.get(user.role, "")
    return f"{settings.FRONTEND_URL}/#/reset?uid={uid}&token={default_token_generator.make_token(user)}{nxt}"


from .emails import email_configured, send_link_email  # noqa: E402,F401  (email_configured is used by admin_bulk)


class PasswordForgotView(APIView):
    """Always answers the same way, whether or not the email exists."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_scope = "recovery"

    def post(self, request):
        email = str(request.data.get("email", "")).strip().lower()
        user = User.objects.filter(email=email, is_active=True).first()
        if user and user.status not in (AccountStatus.SUSPENDED, AccountStatus.ARCHIVED):
            link = password_link(user)
            try:
                send_mail("استعادة كلمة المرور — الحلقة", f"لتعيين كلمة مرور جديدة افتح الرابط:\n{link}\n\nالرابط صالح لمرة واحدة. إن لم تطلب ذلك فتجاهل الرسالة.",
                          settings.DEFAULT_FROM_EMAIL, [user.email])
            except Exception as e:  # noqa: BLE001 — the response stays generic; log only the error type, never the link
                log.error("recovery_email_failed", extra={"error": type(e).__name__})
            audit("auth.recovery_requested", actor=user, target=user, request=request)
        return Response({"message": "إن كان البريد مسجلًا لدينا فستصلك رسالة خلال دقائق."})


class PasswordResetView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_scope = "recovery"

    def post(self, request):
        try:
            uid = force_str(urlsafe_base64_decode(str(request.data.get("uid", ""))))
            user = User.objects.get(pk=uid)
        except Exception:
            user = None
        if user is None or not default_token_generator.check_token(user, str(request.data.get("token", ""))):
            raise ApiError("reset_invalid", "رابط الاستعادة غير صالح أو منتهي الصلاحية. اطلب رابطًا جديدًا.", 400)
        pw = str(request.data.get("password", ""))
        try:
            password_validation.validate_password(pw, user)
        except Exception as e:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"password": [arabic_password_error(e)]})
        first = not user.has_usable_password()   # an invited account setting its password for the first time
        user.set_password(pw)
        user.save(update_fields=["password"])
        AuthToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
        _end_other_sessions(user, keep=None)   # every browser and app signs in again with the new password (C6)
        _clear_failures(user.email)            # the owner of the mailbox is not kept locked out
        audit("auth.password_reset", actor=user, target=user, request=request)
        if first and user.role == Role.TEACHER and not getattr(getattr(user, "teacher_profile", None), "approved_at", None):
            from .teacher_onboarding import notify_admins_teacher_ready

            notify_admins_teacher_ready(user)
        return Response({"message": "تم تعيين كلمة المرور. سجّل الدخول من جديد."})


def _end_other_sessions(user, keep) -> None:
    """End the user's signed-in devices except `keep` (their web session or app token, and its push registration)."""
    from .models import LoginSession
    from .social import end_session

    for s in LoginSession.objects.filter(user=user, ended_at__isnull=True).exclude(pk=getattr(keep, "pk", None)):
        end_session(s)


class PasswordChangeView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "auth"  # it checks the current password: limit guessing with a stolen session

    def post(self, request):
        user = request.user
        if not user.check_password(str(request.data.get("current_password", ""))):
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"current_password": ["كلمة المرور الحالية غير صحيحة."]})
        pw = str(request.data.get("new_password", ""))
        try:
            password_validation.validate_password(pw, user)
        except Exception as e:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"new_password": [arabic_password_error(e)]})
        user.set_password(pw)
        user.save(update_fields=["password"])
        # Sign out other devices: revoke all native tokens except the one making this request.
        keep = request.auth.pk if isinstance(request.auth, AuthToken) else None
        AuthToken.objects.filter(user=user, revoked_at__isnull=True).exclude(pk=keep).update(revoked_at=timezone.now())
        from .social import current_session

        cur = current_session(request)
        _end_other_sessions(user, keep=cur)  # «الأجهزة المسجّلة» no longer lists them (C6)
        from .authentication import is_admin_portal

        if isinstance(request.auth, AuthToken):
            pass
        elif is_admin_portal(request._request):
            # The portal's own session is re-signed; the learner session on this device is a different account's and
            # is left alone (L2: update_session_auth_hash wrote the admin's hash into it and dropped the portal).
            from django.contrib.auth import HASH_SESSION_KEY
            from django.contrib.sessions.backends.db import SessionStore

            from .authentication import ADMIN_COOKIE

            key = request.COOKIES.get(ADMIN_COOKIE)
            if key:
                portal = SessionStore(session_key=key)
                portal[HASH_SESSION_KEY] = user.get_session_auth_hash()
                portal.save()
        else:
            update_session_auth_hash(request, user)  # also gives this browser a new session key
            if cur is not None and cur.session_key:
                cur.session_key = request.session.session_key or ""
                cur.save(update_fields=["session_key"])
        audit("auth.password_changed", actor=user, target=user, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---- Admin MFA -------------------------------------------------------------------------
class MfaSetupView(APIView):
    permission_classes = [IsAdminRole]
    mfa_setup_view = True
    throttle_scope = "auth"

    def post(self, request):
        u = request.user
        if u.mfa_enabled:
            raise ApiError("mfa_already_enabled", "التحقق بخطوتين مفعّل بالفعل.", 409)
        u.mfa_secret = totp.new_secret()
        u.save(update_fields=["mfa_secret"])
        return Response({"secret": u.mfa_secret, "otpauth_uri": totp.provisioning_uri(u.mfa_secret, u.email)})


class MfaConfirmView(APIView):
    permission_classes = [IsAdminRole]
    mfa_setup_view = True
    throttle_scope = "auth"  # six-digit codes: limit guessing

    def post(self, request):
        u = request.user
        if not u.mfa_secret or not totp.verify(u.mfa_secret, str(request.data.get("otp", ""))):
            audit("auth.mfa_failed", actor=u, target=u, request=request, step="confirm")
            raise ApiError("mfa_invalid", "رمز التحقق غير صحيح.", 400)
        u.mfa_enabled = True
        u.save(update_fields=["mfa_enabled"])
        audit("auth.mfa_enabled", actor=u, target=u, request=request)
        audit("admin.mfa_enabled", actor=u, target=u, request=request)
        return Response({"mfa_enabled": True})


# ---- Invitations -----------------------------------------------------------------------
class AcceptInvitationView(APIView):
    """
    teacher_account: creates a teacher account (anonymous caller).
    guardian_link: the signed-in parent becomes the verified guardian of the invitation's student.
    student_teacher: the signed-in student is assigned to the inviting teacher.
    """

    permission_classes = [AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        s = AcceptInvitationSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        invalid = ApiError("invitation_invalid", "رمز الدعوة غير صالح أو منتهي الصلاحية.", 400)
        with transaction.atomic():
            inv = Invitation.find(d["code"])
            if inv is None or not inv.usable:
                raise invalid
            user = request.user if request.user.is_authenticated else None
            if inv.email and user and user.email != inv.email:
                raise invalid
            if inv.purpose == Invitation.Purpose.TEACHER_ACCOUNT:
                if user is not None:
                    raise ApiError("sign_out_first", "سجّل الخروج أولًا لإنشاء حساب المعلم.", 400)
                email = (d.get("email") or inv.email or "").lower()
                if not (email and d.get("password") and d.get("full_name")):
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"email": ["مطلوب"], "full_name": ["مطلوب"], "password": ["مطلوب"]})
                if inv.email and email != inv.email:
                    raise invalid
                if not d.get("gender"):  # the teacher's title: «الأستاذ» / «الأستاذة» (display.py)
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"gender": ["اختر اللقب: الأستاذ أو الأستاذة."]})
                if User.objects.filter(email=email).exists():
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"email": ["هذا البريد مسجّل بالفعل."]})
                try:
                    password_validation.validate_password(d["password"])
                except Exception as e:
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"password": [arabic_password_error(e)]})
                from .display import strip_title

                user = User.objects.create_user(email, d["password"], full_name=strip_title(d["full_name"]), role=Role.TEACHER, gender=d["gender"])
                TeacherProfile.objects.create(user=user)  # account setup ≠ approval: the admin approves separately
                result = {"user": MeSerializer(user).data}
            elif inv.purpose == Invitation.Purpose.ADMIN_ACCOUNT:
                # Email-bound: the account is created only for the invited address, with the inviter's chosen access.
                if user is not None:
                    raise ApiError("sign_out_first", "سجّل الخروج أولًا لإنشاء حساب المسؤول.", 400)
                email = (d.get("email") or "").lower()
                if not (inv.email and email == inv.email and d.get("password") and d.get("full_name")):
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"email": ["اكتب البريد الذي وصلته الدعوة."]})
                if User.objects.filter(email=email).exists():
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"email": ["هذا البريد مسجّل بالفعل."]})
                try:
                    password_validation.validate_password(d["password"])
                except Exception as e:
                    raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"password": [arabic_password_error(e)]})
                from .admin_management import ADMIN_URL, accept_admin_invitation

                user = accept_admin_invitation(inv, email=email, full_name=d["full_name"], password=d["password"], request=request)
                result = {"user": MeSerializer(user).data, "admin_url": ADMIN_URL()}
            elif inv.purpose == Invitation.Purpose.GUARDIAN_LINK:
                if user is None or user.role != Role.PARENT:
                    raise ApiError("parent_required", "سجّل الدخول بحساب ولي الأمر أولًا.", 403)
                link, created = GuardianLink.objects.get_or_create(
                    guardian=user, student=inv.student, status=LinkStatus.ACTIVE,
                    defaults={"created_by": inv.created_by, "approved_by": inv.created_by, "approved_at": timezone.now()},
                )
                result = {"link": GuardianLinkSerializer(link).data}
            else:  # student_teacher
                if user is None or user.role != Role.STUDENT:
                    raise ApiError("student_required", "سجّل الدخول بحساب الطالب أولًا.", 403)
                from .reassign import assign_teacher

                # One teacher per student: accepting the teacher's invitation makes them the teacher (a previous one
                # is ended and told). Already this teacher's student: nothing changes.
                assign_teacher(user, User.objects.select_related("teacher_profile").get(pk=inv.teacher_id), user, source="invitation", request=request)
                result = {"teacher": {"id": inv.teacher_id, "name": inv.teacher.display_name}}
            inv.uses += 1
            inv.save(update_fields=["uses"])
            audit("invitation.accepted", actor=user, target=inv, request=request, purpose=inv.purpose)
        return Response(result, status=201)


# ---- Admin: users, assignments, guardian links -----------------------------------------
def _admin_users():
    return User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED).select_related("student_profile", "teacher_profile").prefetch_related(
        Prefetch("teacher_assignments", queryset=TeacherAssignment.objects.select_related("teacher")),
        Prefetch("guardians", queryset=GuardianLink.objects.select_related("guardian")),
        Prefetch("guardian_links", queryset=GuardianLink.objects.select_related("student")),
    )


class AdminUserList(generics.ListCreateAPIView):
    admin_perm = staticmethod(_people_perm)
    permission_classes = [IsAdminRole]

    def get_serializer_class(self):
        return AdminCreateUserSerializer if self.request.method == "POST" else AdminUserSerializer

    def get_queryset(self):
        from .admin_bulk import USER_FILTERS

        # Search, filters and sort are validated and shared with the bulk "all filtered results" mode.
        return USER_FILTERS.run(_admin_users(), self.request.query_params, sort=self.request.query_params.get("sort"))

    def create(self, request, *args, **kwargs):
        s = AdminCreateUserSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        with transaction.atomic():
            # No password is set: the person sets one through the recovery link sent to them.
            user = User.objects.create_user(d["email"], None, full_name=d["full_name"], role=d["role"], gender=d.get("gender", ""))
            if user.role == Role.STUDENT:
                StudentProfile.objects.create(user=user)
            audit("admin.user_created", actor=request.user, target=user, request=request, role=user.role)
        return Response({**AdminUserSerializer(user, context={"request": request}).data, **_setup_link(request, user)}, status=201)


def send_setup_email(user, actor=None, request=None) -> bool:
    """Email a password-setup link (#/reset, Django's one-use token) and record the delivery result on the account."""
    link = password_link(user)
    if user.role == Role.TEACHER:
        subject = "إعداد حساب المعلم في حَلْقة"
        intro = ("تم إنشاء حساب معلم لك في منصة حَلْقة. اختر كلمة مرور لحسابك من الرابط التالي، ثم سجّل الدخول من صفحة "
                 "الدخول المعتادة ببريدك وكلمة المرور. تعتمد الإدارة حسابك قبل أن يظهر للطلاب.")
    else:
        role = {Role.PARENT: "ولي أمر"}.get(user.role, "طالب")
        subject = "إعداد حسابك في حَلْقة"
        intro = f"أُنشئ لك حساب {role} في حَلْقة لتحفيظ القرآن الكريم. اختر كلمة مرور لحسابك من الرابط التالي، ثم سجّل الدخول."
    sent = send_link_email(user.email, subject=subject, intro=intro, cta="تعيين كلمة المرور", link=link, expires_at=None)
    User.objects.filter(pk=user.pk).update(setup_email_status="sent" if sent else "failed", setup_email_last_at=timezone.now(),
                                           setup_email_count=F("setup_email_count") + 1)
    audit("admin.setup_link_issued", actor=actor, target=user, request=request, emailed=sent)
    return sent


def _setup_link(request, user, share: bool = False) -> dict:
    """Email the password-setup link. The link itself is returned only when the email failed and the owner asked to
    copy it (emergency fallback); the normal flow is direct email."""
    from .admin_access import is_owner

    sent = send_setup_email(user, request.user, request)
    link = password_link(user) if (share and not sent and is_owner(request.user)) else None
    return {"setup_email_sent": sent, "setup_link": link, "sent_to": user.email}


class AdminUserDetail(APIView):
    """Edit a learner/teacher/parent profile (not email, role or password)."""
    admin_perm = staticmethod(_person_perm)

    permission_classes = [IsAdminRole]

    def get(self, request, pk):
        return Response(AdminUserSerializer(generics.get_object_or_404(_admin_users(), pk=pk), context={"request": request}).data)

    def patch(self, request, pk):
        user = generics.get_object_or_404(User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED), pk=pk)
        s = AdminUserUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        if user.role == Role.TEACHER and "full_name" in s.validated_data:
            from .display import strip_title

            s.validated_data["full_name"] = strip_title(s.validated_data["full_name"])  # the title is shown, never stored
        changed = sorted(k for k, v in s.validated_data.items() if getattr(user, k) != v)
        if "phone" in changed:
            from .admin_access import require

            require(request.user, "users.view_contact")  # the number is masked for admins without it
            if user.phone_verified_at:
                raise ApiError("phone_verified", "رقم الهاتف مؤكد؛ يغيّره صاحب الحساب من «تأكيد رقم الهاتف» بعد تأكيد الرقم الجديد.", 409,
                               {"phone": ["رقم مؤكد لا يُعدَّل من هنا."]})
        for k in changed:
            setattr(user, k, s.validated_data[k])
        if changed:
            user.save(update_fields=changed)
            audit("admin.user_updated", actor=request.user, target=user, request=request, fields=changed)
        return Response(AdminUserSerializer(_admin_users().get(pk=pk), context={"request": request}).data)


class AdminUserSetupLink(APIView):
    """New password-setup link for a user (e.g. a parent who never set one, or lost access)."""
    admin_perm = "invitations.send"

    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        user = generics.get_object_or_404(User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED), pk=pk, is_active=True)
        if user.status in (AccountStatus.SUSPENDED, AccountStatus.ARCHIVED):
            raise ApiError("suspended", "الحساب موقوف أو مؤرشف. أعد تفعيله أولًا.", 409)
        if user.setup_email_last_at and user.setup_email_last_at > timezone.now() - timedelta(seconds=30) and request.data.get("share") is not True:
            raise ApiError("too_soon", "أُرسل رابط الإعداد قبل لحظات. انتظر قليلًا ثم أعد المحاولة.", 429)
        return Response(_setup_link(request, user, share=request.data.get("share") is True))


class AdminUserCounts(APIView):
    """Status counts per role, for the filter chips."""
    admin_perm = staticmethod(_people_perm)

    permission_classes = [IsAdminRole]

    def get(self, request):
        qs = User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED)
        if request.query_params.get("role"):
            qs = qs.filter(role=request.query_params["role"])
        out = {s: 0 for s in AccountStatus.values if s != AccountStatus.DELETED}
        for r in qs.values("status").annotate(n=Count("id")):
            out[r["status"]] = r["n"]
        out["all"] = sum(n for s, n in out.items() if s != AccountStatus.ARCHIVED)  # "all" = everyone not archived
        if request.query_params.get("role") == Role.TEACHER:
            out["unapproved"] = qs.exclude(status=AccountStatus.ARCHIVED).filter(Q(teacher_profile__isnull=True) | Q(teacher_profile__approved_at__isnull=True)).count()
        if request.query_params.get("role") == Role.STUDENT:
            out["unlinked"] = qs.exclude(status=AccountStatus.ARCHIVED).exclude(teacher_assignments__active=True).count()
        return Response(out)


class AdminTeacherApproval(APIView):
    """Approve a teacher so learners can find and book them; `{"approved": false, "reason": …}` withdraws it."""
    admin_perm = "teachers.approve"

    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        t = generics.get_object_or_404(User, pk=pk, role=Role.TEACHER)
        approve = request.data.get("approved", True) not in (False, "false", 0, "0")
        reason = str(request.data.get("reason", "")).strip()[:200]
        if not approve and len(reason) < 3:
            raise ApiError("invalid", "اكتب سبب سحب الاعتماد.", 400, {"reason": ["اكتب سبب سحب الاعتماد."]})
        prof, _ = TeacherProfile.objects.get_or_create(user=t)
        prof.approved_at = timezone.now() if approve else None
        prof.save(update_fields=["approved_at"])
        confirmed = []
        if approve:
            from .riwayat import verify_pending

            confirmed = verify_pending(t, request.user)  # approving confirms the Riwayat the teacher chose (shown first)
        if approve and t.status == AccountStatus.PENDING:
            t.status = AccountStatus.ACTIVE
            t.save(update_fields=["status"])
        audit("admin.teacher_approval", actor=request.user, target=t, request=request, approved=approve, reason=reason, riwayat_confirmed=confirmed)
        from .teacher_onboarding import notify_teacher_approval

        notify_teacher_approval(t, approve, reason)
        return Response(AdminUserSerializer(_admin_users().get(pk=pk), context={"request": request}).data)


class AdminUserStatus(APIView):
    admin_perm = staticmethod(_status_perm)
    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        user = generics.get_object_or_404(User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED), pk=pk)
        s = StatusChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        from .admin_access import holder_guard

        refused = holder_guard(request.user, user, new_status=s.validated_data["status"])
        if refused:
            raise ApiError("admin_holder", refused, 403)
        old = user.status
        if old == AccountStatus.SUSPENDED and s.validated_data["status"] == AccountStatus.ACTIVE and len(s.validated_data["reason"].strip()) < 3:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"reason": ["اذكر سبب إعادة التفعيل."]})
        user.status = s.validated_data["status"]
        user.status_reason, user.status_changed_at = s.validated_data["reason"].strip()[:200], timezone.now()
        user.save(update_fields=["status", "status_reason", "status_changed_at"])
        if user.status in (AccountStatus.SUSPENDED, AccountStatus.ARCHIVED):
            # Sessions are re-checked on every request; native tokens are revoked outright.
            AuthToken.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
        audit("admin.user_status", actor=request.user, target=user, request=request, old=old, new=user.status, reason=s.validated_data["reason"])
        return Response(AdminUserSerializer(_admin_users().get(pk=pk), context={"request": request}).data)


class AdminAssignmentCreate(APIView):
    """POST {teacher, student}: make `teacher` the student's ONLY active teacher (reassign.assign_teacher: the previous
    assignment is ended and kept as history, everyone affected is notified, all in one transaction).
    201 with the active assignment; 200 when that teacher was already assigned (nothing changes)."""
    admin_perm = "teachers.assign"
    permission_classes = [IsAdminRole]

    def post(self, request):
        from .reassign import assign_teacher

        def pick(k):
            v = request.data.get(k)
            return User.objects.select_related("teacher_profile").filter(pk=v).first() if str(v or "").isdigit() else None

        a, ended, changed = assign_teacher(pick("student"), pick("teacher"), request.user, source="admin_record", request=request)
        return Response(assignment_out(a, ended), status=201 if changed else 200)


def assignment_out(a: TeacherAssignment, ended: TeacherAssignment | None = None) -> dict:
    from .reassign import teacher_title

    return {"id": a.pk, "teacher": a.teacher_id, "student": a.student_id, "active": a.active, "created_at": a.created_at,
            "teacher_name": teacher_title(a.teacher), "previous": {"id": ended.pk, "teacher": ended.teacher_id} if ended else None}


class AdminAssignmentEnd(APIView):
    admin_perm = "teachers.assign"
    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        from .reassign import end_assignment

        a = generics.get_object_or_404(TeacherAssignment, pk=pk, active=True)
        end_assignment(a, request.user, request=request)
        return Response(status=204)


class AdminGuardianLinkCreate(generics.CreateAPIView):
    """Admin process for verified guardian links (alternative to invitations)."""
    admin_perm = "parents.link_child"

    permission_classes = [IsAdminRole]
    serializer_class = GuardianLinkSerializer

    def perform_create(self, serializer):
        d = serializer.validated_data
        if GuardianLink.objects.filter(guardian=d["guardian"], student=d["student"]).exclude(status=LinkStatus.REVOKED).exists():
            raise ApiError("already_linked", "ولي الأمر مرتبط بهذا الطالب بالفعل.", 409)
        obj = serializer.save(status=LinkStatus.ACTIVE, created_by=self.request.user, approved_by=self.request.user, approved_at=timezone.now())
        audit("admin.guardian_linked", actor=self.request.user, target=obj, request=self.request)


class AdminGuardianLinkRevoke(APIView):
    admin_perm = "parents.link_child"
    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        link = generics.get_object_or_404(GuardianLink.objects.exclude(status=LinkStatus.REVOKED), pk=pk)
        link.status, link.revoked_at = LinkStatus.REVOKED, timezone.now()
        link.save(update_fields=["status", "revoked_at"])
        audit("admin.guardian_revoked", actor=request.user, target=link, request=request, reason=str(request.data.get("reason", ""))[:200])
        return Response(status=204)


# ---- Role views ----------------------------------------------------------------------
class TeacherDirectory(generics.ListAPIView):
    """Approved, active teachers that learners can browse and book."""

    permission_classes = [IsLearningUser]
    serializer_class = TeacherPublicSerializer

    def get_queryset(self):
        qs = User.objects.filter(role=Role.TEACHER, status=AccountStatus.ACTIVE, is_active=True,
                                 teacher_profile__approved_at__isnull=False).select_related("teacher_profile").order_by("full_name")
        q = self.request.query_params.get("q")
        if q:
            qs = qs.filter(Q(full_name__icontains=q) | Q(teacher_profile__specialization__icontains=q))
        tag = self.request.query_params.get("tag")
        if tag:
            qs = qs.filter(teacher_profile__tags__contains=[tag])
        riwayah = self.request.query_params.get("riwayah")
        if riwayah:
            from .qiraat import RIWAYAH_QIRAAH

            if riwayah not in RIWAYAH_QIRAAH:
                raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"riwayah": ["رواية غير معروفة."]})
            # one condition set on the same row: a confirmed qualification for that Riwayah
            qs = qs.filter(riwayat__riwayah__code=riwayah, riwayat__verified_at__isnull=False).distinct()
        from .models import TeacherRiwayah

        return qs.prefetch_related(Prefetch("riwayat", to_attr="confirmed_riwayat", queryset=TeacherRiwayah.objects.filter(
            verified_at__isnull=False).select_related("riwayah__qiraah").order_by("riwayah__qiraah__order", "riwayah__order")))


class TeacherDetail(generics.RetrieveAPIView):
    permission_classes = [IsLearningUser]
    serializer_class = TeacherPublicSerializer

    def get_queryset(self):
        return TeacherDirectory.get_queryset(self)


class MyStudents(generics.ListAPIView):
    permission_classes = [IsTeacher]
    serializer_class = TeacherStudentSerializer

    def get_queryset(self):
        return User.objects.filter(pk__in=assigned_student_ids(self.request.user)).select_related("student_profile").prefetch_related(
            "guardians").order_by("full_name")


class MyChildren(generics.ListAPIView):
    permission_classes = [IsParent]
    serializer_class = MeSerializer

    def get_queryset(self):
        return User.objects.filter(pk__in=linked_child_ids(self.request.user), status=AccountStatus.ACTIVE).order_by("full_name")


# Re-exported for tests that need to call bearer auth directly.
__all__ = ["BearerTokenAuthentication"]


class AdminUserPromoteTeacher(APIView):
    """Student → Teacher, one account at a time (same id, email, password and history). See promotion.py."""
    admin_perm = "users.promote_teacher"

    permission_classes = [IsAdminRole]

    def post(self, request, pk):
        from .promotion import PromotionRefused, promote_to_teacher

        reason = str(request.data.get("reason", "")).strip()[:200]
        if len(reason) < 3:
            raise ApiError("invalid", "تحقق من البيانات المُدخلة.", 400, {"reason": ["اكتب سبب الترقية (3 أحرف على الأقل)."]})
        if str(request.data.get("confirm", "")).strip() != "ترقية":
            raise ApiError("confirm_required", "اكتب «ترقية» للتأكيد.", 400, {"confirm": ["اكتب «ترقية» للتأكيد."]})
        approve = request.data.get("approve") is True
        try:
            r = promote_to_teacher(pk, request.user, reason=reason, approve=approve, request=request)
        except PromotionRefused as e:
            raise ApiError(e.code, e.message, 404 if e.code == "not_found" else 409) from None
        out = {k: v for k, v in r.items() if k != "user"}
        return Response({**out, "person": AdminUserSerializer(_admin_users().get(pk=pk), context={"request": request}).data})


class AdminDeletePreflight(APIView):
    """What «حذف نهائي» would do for this account (no change): upcoming sessions for a teacher, removed vs anonymized."""
    admin_perm = "users.delete_permanent"
    permission_classes = [IsAdminRole]

    def get(self, request, pk):
        from .erase import preflight

        u = generics.get_object_or_404(User.objects.exclude(role=Role.ADMIN).exclude(status=AccountStatus.DELETED), pk=pk)
        return Response(preflight(u))
