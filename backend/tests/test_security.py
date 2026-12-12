"""Pack prompt 24: security regressions — headers, admin two-step verification, login lockout, cross-role access."""
import pytest
from django.utils import timezone

from apps.accounts import totp
from apps.assessments.models import Answer
from apps.learning.models import ReviewSchedule
from apps.scheduling.models import Booking

from .conftest import PW, client_for, make_user, occurrence
from .test_lessons_quizzes import qids, quiz, rec_upload  # noqa: F401 (fixture)
from .test_media_submissions import FB, _private_root, assignment, submit, upload  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


def test_security_headers_on_api_and_health(client):
    for path in ("/api/health", "/api/v1/settings/public"):
        r = client.get(path)
        csp = r["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-eval" not in csp and "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
        assert "microphone=(self)" in r["Permissions-Policy"] and "camera=()" in r["Permissions-Policy"]
        assert r["X-Frame-Options"] == "DENY" and r["X-Content-Type-Options"] == "nosniff"


# ---- admin two-step verification ------------------------------------------------------
def test_admin_must_enable_mfa_before_using_admin_apis(world, settings):
    settings.ADMIN_REQUIRE_MFA = True
    c = client_for(world.admin)
    r = c.get("/api/v1/admin/users")
    assert r.status_code == 403 and r.json()["code"] == "mfa_setup_required"
    me = c.get("/api/v1/me").json()
    assert me["mfa_required"] is True and me["mfa_enabled"] is False
    secret = c.post("/api/v1/admin/mfa/setup").json()["secret"]  # still reachable
    assert c.post("/api/v1/admin/mfa/confirm", {"otp": totp._code(secret, int(__import__("time").time()) // 30)}, format="json").json() == {"mfa_enabled": True}
    assert c.get("/api/v1/admin/users").status_code == 200
    # Learning users never see the flag set.
    assert client_for(world.t1).get("/api/v1/me").json()["mfa_required"] is False


def test_mfa_requirement_can_be_off_in_development(world, settings):
    settings.ADMIN_REQUIRE_MFA = False
    assert client_for(world.admin).get("/api/v1/admin/users").status_code == 200


# ---- lockout and throttles ------------------------------------------------------------
def test_account_locks_after_repeated_failures_from_any_ip(world, settings, client):
    """A guessing attack spread over many addresses still locks the account (the account-wide limit, audit C2)."""
    settings.LOGIN_LOCKOUT_FAILURES, settings.LOGIN_LOCKOUT_GLOBAL_FAILURES = 10, 3
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "auth": "1000/min"}}
    for i in range(3):
        r = client.post("/api/v1/auth/login", {"email": "S1@x.test", "password": "wrong"}, format="json", REMOTE_ADDR=f"10.0.0.{i}")
        assert r.status_code == 400
    r = client.post("/api/v1/auth/login", {"email": "s1@x.test", "password": PW}, format="json", REMOTE_ADDR="10.9.9.9")
    assert r.status_code == 429 and r.json()["code"] == "account_locked"  # even the right password waits
    # Another account is unaffected, and the lock is recorded without the address.
    assert client.post("/api/v1/auth/login", {"email": "s2@x.test", "password": PW}, format="json").status_code == 200
    from apps.core.models import AuditEvent

    ev = AuditEvent.objects.get(action="auth.locked")
    assert "s1@" not in str(ev.data)


def test_lockout_lasts_the_full_period_from_the_locking_failure(settings, monkeypatch):
    """M5a: the lock is held for LOGIN_LOCKOUT_MINUTES from the failure that reaches the limit (the cache-based counter
    reset its expiry to the 5-minute cache default on every increment)."""
    from datetime import timedelta

    from apps.accounts import views as v

    settings.LOGIN_LOCKOUT_GLOBAL_FAILURES, settings.LOGIN_LOCKOUT_MINUTES = 3, 15
    t0 = timezone.now()
    at = lambda minutes: monkeypatch.setattr(timezone, "now", lambda: t0 + timedelta(minutes=minutes))  # noqa: E731
    for m in (0, 10, 14):  # inside one 15-minute window
        at(m)
        v._record_failure("victim@x.test")
    for m, locked in ((14, True), (20, True), (28.9, True), (29.1, False)):
        at(m)
        assert v._locked("victim@x.test") is locked, m
    at(40)  # a new window starts from one
    v._record_failure("victim@x.test")
    assert not v._locked("victim@x.test")
    from apps.accounts.models import LoginFailure

    assert LoginFailure.objects.get().failures == 1 and "victim" not in LoginFailure.objects.get().key


def test_old_failures_outside_the_window_do_not_add_up(settings, monkeypatch):
    from datetime import timedelta

    from apps.accounts import views as v

    settings.LOGIN_LOCKOUT_GLOBAL_FAILURES, settings.LOGIN_LOCKOUT_MINUTES = 3, 15
    t0 = timezone.now()
    for m in (0, 10, 16):  # the third falls in a new window
        monkeypatch.setattr(timezone, "now", lambda m=m: t0 + timedelta(minutes=m))
        v._record_failure("v2@x.test")
    assert not v._locked("v2@x.test")


@pytest.mark.django_db(transaction=True)
def test_concurrent_failures_are_all_counted(settings):
    """M5a: 20 failures at once from separate database connections (as from several workers/instances) are counted
    exactly, and the lock is announced once."""
    import threading

    from django.db import connection

    from apps.accounts import views as v
    from apps.accounts.models import LoginFailure
    from apps.core.models import AuditEvent

    settings.LOGIN_LOCKOUT_GLOBAL_FAILURES = 20
    go, errors = threading.Barrier(20), []

    def guess():
        try:
            go.wait()
            v._record_failure("victim@x.test")
        except Exception as e:  # noqa: BLE001 — reported below
            errors.append(e)
        finally:
            connection.close()

    threads = [threading.Thread(target=guess) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert LoginFailure.objects.get().failures == 20 and v._locked("victim@x.test")
    assert AuditEvent.objects.filter(action="auth.locked").count() == 1


def test_successful_login_resets_the_counter(world, settings, client):
    settings.LOGIN_LOCKOUT_FAILURES = 3
    bad = {"email": "s1@x.test", "password": "wrong"}
    for _ in range(2):
        client.post("/api/v1/auth/login", bad, format="json")
    assert client.post("/api/v1/auth/login", {"email": "s1@x.test", "password": PW}, format="json").status_code == 200
    for _ in range(2):
        client.post("/api/v1/auth/login", bad, format="json")
    assert client.post("/api/v1/auth/login", {"email": "s1@x.test", "password": PW}, format="json").status_code == 200


def test_password_change_is_rate_limited(world):
    c = client_for(world.s1)
    codes = [c.post("/api/v1/auth/password/change", {"current_password": "guess", "new_password": "x"}, format="json").status_code
             for _ in range(12)]
    assert codes[0] == 400 and codes[-1] == 429


# ---- cross-role object access sweep ----------------------------------------------------
def test_no_role_can_reach_another_learners_objects(world, quiz):  # noqa: F811
    """Every id-bearing endpoint, called by people with no relationship to s1's data, answers 403/404 — never data."""
    s1 = client_for(world.s1)
    task = assignment(world)
    media = upload(s1).json()["id"]
    sub = submit(s1, task, media).json()["id"]
    loose = upload(s1).json()["id"]  # not submitted
    booking = Booking.objects.create(occurrence=occurrence(world.t1, in_hours=-1), student=world.s1, idempotency_key="sec")
    attempt = s1.post(f"/api/v1/tests/{quiz.id}/attempts").json()["id"]
    q = qids(quiz)
    s1.post(f"/api/v1/attempts/{attempt}/submit", {"answers": [{"question": q["recitation"], "recording": rec_upload(s1)}]}, format="json")
    answer = Answer.objects.get(attempt_id=attempt, question_id=q["recitation"]).pk
    sch = ReviewSchedule.objects.create(student=world.s1, teacher=world.t1, source=task, surah=67, ayah_from=1, ayah_to=10,
                                        next_due=timezone.localdate())
    sid = world.s1.id
    calls = [
        ("get", f"/api/v1/assignments/{task.pk}"), ("post", f"/api/v1/assignments/{task.pk}/start"),
        ("post", f"/api/v1/assignments/{task.pk}/submissions"), ("get", f"/api/v1/submissions/{sub}"),
        ("post", f"/api/v1/submissions/{sub}/feedback"), ("get", f"/api/v1/media/{media}"), ("get", f"/api/v1/media/{media}/content"),
        ("get", f"/api/v1/media/{loose}"), ("get", f"/api/v1/bookings/{booking.pk}"), ("post", f"/api/v1/bookings/{booking.pk}/cancel"),
        ("post", f"/api/v1/bookings/{booking.pk}/reschedule"), ("post", f"/api/v1/bookings/{booking.pk}/attendance"),
        ("get", f"/api/v1/attempts/{attempt}"), ("post", f"/api/v1/attempts/{attempt}/submit"), ("post", f"/api/v1/answers/{answer}/grade"),
        ("get", f"/api/v1/teacher/students/{sid}/progress"), ("get", f"/api/v1/teacher/students/{sid}/review-schedules"),
        ("patch", f"/api/v1/teacher/review-schedules/{sch.pk}"), ("get", f"/api/v1/parent/children/{sid}/progress"),
        ("get", f"/api/v1/admin/users/{sid}"), ("post", f"/api/v1/admin/users/{sid}/setup-link"),
        ("post", f"/api/v1/admin/users/{sid}/status"), ("get", "/api/v1/admin/progress"), ("get", "/api/v1/admin/audit"),
    ]
    strangers = {"other student": world.s2, "other teacher": world.t2, "unlinked parent": make_user("p9@x.test", role="parent")}
    spare = occurrence(world.t1, in_hours=72).pk
    leaks = []
    for who, user in strangers.items():
        c = client_for(user)
        own_media = upload(c).json().get("id") if user.role == "student" else None
        for i, (method, url) in enumerate(calls):
            # A complete, valid payload, so the answer reflects the ownership check rather than missing input.
            body = {"reason": "سبب كافٍ", "status": "suspended", "media": own_media or "", "occurrence": spare, **FB}
            if method == "get":
                body = {}
            r = getattr(c, method)(url, body, format="json", HTTP_IDEMPOTENCY_KEY=f"sweep-{who}-{i}")
            if r.status_code not in (403, 404, 405):
                leaks.append((who, method, url, r.status_code))
    assert leaks == []
    # The owner and the right teacher still can (the sweep is not passing because everything is closed).
    assert s1.get(f"/api/v1/submissions/{sub}").status_code == 200
    assert client_for(world.t1).get(f"/api/v1/teacher/students/{sid}/progress").status_code == 200
    assert client_for(world.p1).get(f"/api/v1/parent/children/{sid}/progress").status_code == 200


def test_password_hash_fits_small_instances_and_old_hashes_upgrade(settings):
    from django.contrib.auth.hashers import Argon2PasswordHasher, check_password, identify_hasher, make_password

    from apps.accounts.hashers import SmallArgon2PasswordHasher

    settings.PASSWORD_HASHERS = ["apps.accounts.hashers.SmallArgon2PasswordHasher", "django.contrib.auth.hashers.PBKDF2PasswordHasher"]
    new = make_password("correct horse 9")
    assert identify_hasher(new).algorithm == "argon2" and "m=19456,t=2,p=1" in new
    old = Argon2PasswordHasher().encode("correct horse 9", "saltsaltsalt")  # Django default (m=102400, p=8)
    upgraded = []
    assert check_password("correct horse 9", old, setter=lambda raw: upgraded.append(make_password(raw)))
    assert upgraded and "m=19456" in upgraded[0]
    assert not check_password("wrong", new)
    assert SmallArgon2PasswordHasher.memory_cost <= 32 * 1024


def test_ayah_audio_is_off_until_a_source_is_approved(client, settings):
    """Owner decision (16 October 2026): no unlicensed recitation audio. Off by default, no audio host allowed."""
    from apps.core.middleware import build_csp

    assert client.get("/api/v1/settings/public").json()["ayah_audio"] is None
    assert "everyayah" not in build_csp() and "alquran" not in build_csp()
    settings.AYAH_AUDIO_URL = "https://audio.example.org/r/{surah}{ayah}.mp3"
    settings.AYAH_AUDIO_NAME = "قارئ مرخّص"
    assert client.get("/api/v1/settings/public").json()["ayah_audio"] == {"provider": "template", "url": settings.AYAH_AUDIO_URL, "name": "قارئ مرخّص"}
    media = build_csp().split("media-src")[1].split(";")[0]
    assert "https://audio.example.org" in media


@pytest.mark.django_db
def test_me_protected_fields_cannot_be_changed():
    """Regression (22–23 Oct): `PATCH me` must never change role, status, email or two-step verification."""
    from apps.accounts.models import AccountStatus, Role

    u2 = make_user("me-guard2@x.test")
    r = client_for(u2).patch("/api/v1/me", {"role": "admin", "status": "suspended", "email": "evil@x.test", "mfa_enabled": True,
                                            "full_name": "اسم جديد"}, format="json")
    assert r.status_code == 200
    u2.refresh_from_db()
    assert (u2.role, u2.status, u2.email, u2.mfa_enabled, u2.full_name) == (Role.STUDENT, AccountStatus.ACTIVE, "me-guard2@x.test", False, "اسم جديد")
    assert r.json()["role"] == "student"


# ---- H1: the client address comes from the trusted proxy hop, never from what the client wrote ----------------
def test_forged_forwarded_for_does_not_reset_the_throttle(db, client):
    codes = [client.post("/api/v1/auth/password/forgot", {"email": f"nobody{i}@x.test"}, content_type="application/json",
                         HTTP_X_FORWARDED_FOR=f"10.0.0.{i}, 203.0.113.7").status_code for i in range(7)]
    assert codes[:5] == [200] * 5 and codes[-1] == 429


def test_client_ip_uses_the_trusted_hop_and_ignores_garbage(rf, settings):
    from apps.core.audit import client_ip

    req = rf.get("/", HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.7", REMOTE_ADDR="169.254.1.1")
    assert client_ip(req) == "203.0.113.7"
    assert client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="not-an-ip", REMOTE_ADDR="169.254.1.1")) == "169.254.1.1"
    assert client_ip(None) is None
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "NUM_PROXIES": 0}
    assert client_ip(req) == "169.254.1.1"


@pytest.mark.parametrize("url,param", [("/api/v1/assignments", "student"), ("/api/v1/submissions", "assignment")])
def test_non_numeric_filters_are_a_400_not_a_500(world, url, param):
    """L1: a malformed id in a list filter is a validation error, never an unhandled 500."""
    c = client_for(world.t1)
    for bad in ("abc", "1.5", "-1", "1 OR 1=1"):
        r = c.get(url, {param: bad})
        assert r.status_code == 400 and r.json()["code"] == "invalid", (bad, r.status_code)
    assert c.get(url, {param: str(world.s1.pk)}).status_code == 200
