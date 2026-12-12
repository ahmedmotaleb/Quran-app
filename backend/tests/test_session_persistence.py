"""Sign-in persistence and sign-in failures (auth audit, 12 Dec 2026).

- 30-day sliding web sessions with a 90-day limit from the sign-in; renewal written at most once a day.
- Admin portal: 7-day sliding session, never brought back after sign-out.
- Email typed with capitals, spaces or invisible marks; rows stored with capitals.
- Failure reasons in the server log (never the address or password); the hint; closed / suspended / locked accounts.
- Lockout per account and address; failed-attempts-only rate limit; reset clears the lock and signs devices out.
"""
import logging
from datetime import datetime, timedelta, timezone as dt_tz

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import sessions as S
from apps.accounts.authentication import ADMIN_COOKIE
from apps.accounts.models import AccountStatus, LoginSession, User
from apps.accounts.throttles import LoginFailureThrottle

from .conftest import PW, make_user

DAY = 86400
LOGIN = "/api/v1/auth/login"
PORTAL = {"HTTP_X_HALQA_PORTAL": "admin"}


def web_login(email="s1@x.test", password=PW, client=None, **extra):
    c = client or APIClient()
    r = c.post(LOGIN, {"identifier": email, "password": password}, format="json", **extra)
    return c, r


def session_of(c) -> SessionStore:
    return SessionStore(session_key=c.cookies["sessionid"].value)


def days_left(expire_date) -> float:
    return (expire_date - timezone.now()).total_seconds() / DAY


def age_session(key: str, *, expires_in_days: float, signed_in_days_ago: float | None = None) -> None:
    """Make a stored session look older: its expiry nearer, its sign-in further back (as days pass)."""
    s = SessionStore(session_key=key)
    s.load()
    if signed_in_days_ago is not None:
        s[S.LOGIN_AT] = int(datetime.now(dt_tz.utc).timestamp() - signed_in_days_ago * DAY)
    s.set_expiry(datetime.now(dt_tz.utc) + timedelta(days=expires_in_days))
    s.save()


# ---- 30-day sliding web session -------------------------------------------------------------
def test_web_sign_in_lasts_30_days_and_records_the_sign_in_time(world):
    c, r = web_login()
    assert r.status_code == 200
    assert 29.9 < c.cookies["sessionid"]["max-age"] / DAY <= 30
    row = Session.objects.get(session_key=c.cookies["sessionid"].value)
    assert 29.9 < days_left(row.expire_date) <= 30
    assert isinstance(session_of(c).get(S.LOGIN_AT), int)


def test_use_pushes_the_end_forward_but_writes_at_most_once_a_day(world):
    c, _ = web_login()
    key = c.cookies["sessionid"].value
    # Used again right away: nothing is written, no new cookie.
    r = c.get("/api/v1/me")
    assert r.status_code == 200 and "sessionid" not in r.cookies
    # Three days later (the end is 27 days away): the next use renews it to 30 days.
    age_session(key, expires_in_days=27, signed_in_days_ago=3)
    r = c.get("/api/v1/me")
    assert r.status_code == 200 and 29.9 < r.cookies["sessionid"]["max-age"] / DAY <= 30
    assert 29.9 < days_left(Session.objects.get(session_key=key).expire_date) <= 30


def test_session_never_outlives_90_days_from_the_sign_in(world):
    c, _ = web_login()
    key = c.cookies["sessionid"].value
    age_session(key, expires_in_days=10, signed_in_days_ago=85)   # used every day for 85 days
    r = c.get("/api/v1/me")
    assert r.status_code == 200
    assert 4.9 < days_left(Session.objects.get(session_key=key).expire_date) <= 5   # 90 days, not 30 more


def test_expired_session_is_signed_out(world):
    c, _ = web_login()
    Session.objects.filter(session_key=c.cookies["sessionid"].value).update(expire_date=timezone.now() - timedelta(seconds=1))
    r = c.get("/api/v1/me")
    assert r.status_code == 401 and r.json()["code"] == "not_authenticated"


def test_session_from_before_this_change_is_kept_and_starts_its_window(world):
    """Sessions created under the old 14-day rule (no sign-in time, no explicit expiry) keep working and slide."""
    c, _ = web_login()
    key = c.cookies["sessionid"].value
    s = SessionStore(session_key=key)
    data = s.load()
    data.pop(S.LOGIN_AT, None)
    data.pop("_session_expiry", None)
    data["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"   # what older sessions name
    Session.objects.filter(session_key=key).update(session_data=s.encode(data), expire_date=timezone.now() + timedelta(days=2))
    r = c.get("/api/v1/me")
    assert r.status_code == 200
    s = SessionStore(session_key=key)
    assert isinstance(s.get(S.LOGIN_AT), int) and 29.9 < days_left(Session.objects.get(session_key=key).expire_date) <= 30


def test_logout_ends_the_session_for_good(world):
    c, _ = web_login()
    key = c.cookies["sessionid"].value
    assert c.post("/api/v1/auth/logout").status_code == 204
    assert not Session.objects.filter(session_key=key).exists()
    assert c.get("/api/v1/me").status_code == 401
    assert LoginSession.objects.get(user=world.s1).ended_at is not None


def test_requests_at_once_with_an_ended_session_all_get_401(world):
    """The app's single sign-out handler relies on every request answering 401 (never 403 or 500) once ended."""
    c, _ = web_login()
    Session.objects.filter(session_key=c.cookies["sessionid"].value).delete()
    codes = {c.get(p).status_code for p in ("/api/v1/me", "/api/v1/notifications", "/api/v1/me", "/api/v1/teachers")}
    assert codes == {401}


def test_expired_sessions_are_removed_by_the_hourly_job(world):
    c, _ = web_login()
    key = c.cookies["sessionid"].value
    Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(days=1))
    call_command("run_scheduled")
    assert not Session.objects.filter(session_key=key).exists()


# ---- admin portal: 7 days sliding -------------------------------------------------------------
def admin_login(world):
    c = APIClient()
    r = c.post("/api/v1/admin/auth/login", {"identifier": "admin@x.test", "password": PW, "otp": ""}, format="json", **PORTAL)
    assert r.status_code == 200, r.json()
    return c


def test_admin_portal_session_slides_over_7_days(world):
    c = admin_login(world)
    key = c.cookies[ADMIN_COOKIE].value
    assert 6.9 < c.cookies[ADMIN_COOKIE]["max-age"] / DAY <= 7
    r = c.get("/api/v1/me", **PORTAL)
    assert r.status_code == 200 and ADMIN_COOKIE not in r.cookies   # renewed at most once a day
    age_session(key, expires_in_days=5, signed_in_days_ago=2)
    r = c.get("/api/v1/me", **PORTAL)
    assert r.status_code == 200 and 6.9 < r.cookies[ADMIN_COOKIE]["max-age"] / DAY <= 7
    assert 6.9 < days_left(Session.objects.get(session_key=key).expire_date) <= 7


def test_admin_portal_sign_out_is_not_undone_by_renewal(world):
    c = admin_login(world)
    key = c.cookies[ADMIN_COOKIE].value
    age_session(key, expires_in_days=1, signed_in_days_ago=6)   # due for renewal on this very request
    assert c.post("/api/v1/auth/logout", **PORTAL).status_code == 204
    assert not Session.objects.filter(session_key=key).exists()
    assert c.get("/api/v1/me", **PORTAL).status_code == 401


def test_admin_password_change_survives_renewal_in_the_same_request(world):
    c = admin_login(world)
    age_session(c.cookies[ADMIN_COOKIE].value, expires_in_days=1, signed_in_days_ago=6)
    r = c.post("/api/v1/auth/password/change", {"current_password": PW, "new_password": "a-new-long-passphrase-42"},
               format="json", **PORTAL)
    assert r.status_code == 204
    assert c.get("/api/v1/me", **PORTAL).status_code == 200   # the new hash was kept, not overwritten


# ---- email typed differently ----------------------------------------------------------------
@pytest.mark.parametrize("typed", ["S1@X.TEST", "  s1@x.test  ", "‏s1@x.test‎", "s1@x.test ", "​S1@x.Test"])
def test_sign_in_with_capitals_spaces_or_invisible_marks(world, typed):
    _, r = web_login(typed)
    assert r.status_code == 200, (typed, r.json())


def test_account_stored_with_capitals_still_signs_in(world):
    User.objects.filter(pk=world.s1.pk).update(email="Mixed.Case@X.test")   # written outside User.save
    _, r = web_login("mixed.case@x.test")
    assert r.status_code == 200 and r.json()["user"]["id"] == world.s1.pk


def test_password_is_never_trimmed(world):
    world.s1.set_password(" spaced passphrase 9 ")
    world.s1.save()
    assert web_login(password=" spaced passphrase 9 ")[1].status_code == 200
    assert web_login(password="spaced passphrase 9")[1].status_code == 400


# ---- failures: clear answers and traceable logs -----------------------------------------------
def reasons(caplog):
    return [getattr(r, "reason", None) for r in caplog.records if r.msg in ("login_failed", "login_refused")]


def test_failure_reasons_are_logged_without_personal_data(world, caplog):
    caplog.set_level(logging.WARNING)
    make_user("nopw@x.test")
    User.objects.filter(email="nopw@x.test").update(password="!unusable")
    for email, pw in (("ghost@x.test", PW), ("nopw@x.test", PW), ("s1@x.test", "wrong-one")):
        r = web_login(email, pw)[1]
        body = r.json()
        assert r.status_code == 400 and body["code"] == "bad_credentials"
        assert body["message"] == "البريد أو رقم الهاتف أو كلمة المرور غير صحيحة." and "نسيت كلمة المرور" in body["hint"]
    assert reasons(caplog) == ["unknown_account", "no_password", "bad_password"]
    dump = " ".join(str(vars(r)) for r in caplog.records)
    assert "x.test" not in dump and PW not in dump and "wrong-one" not in dump


def test_closed_account_with_the_right_password_is_told_so(world, caplog):
    caplog.set_level(logging.WARNING)
    User.objects.filter(pk=world.s1.pk).update(is_active=False)
    r = web_login()[1]
    assert r.status_code == 403 and r.json()["code"] == "account_closed"
    r = web_login(password="wrong")[1]
    assert r.status_code == 400 and r.json()["code"] == "bad_credentials"   # nothing told without the password
    assert reasons(caplog) == ["inactive", "bad_password"]


def test_suspended_and_pending_accounts_get_their_own_answer(world):
    User.objects.filter(pk=world.s1.pk).update(status=AccountStatus.SUSPENDED)
    assert web_login()[1].json()["code"] == "account_suspended"
    User.objects.filter(pk=world.s1.pk).update(status=AccountStatus.PENDING)
    assert web_login()[1].json()["code"] == "account_pending"


# ---- lockout and rate limits ------------------------------------------------------------------
def test_a_strangers_guesses_do_not_lock_the_owner_out_of_their_network(world, settings):
    settings.LOGIN_LOCKOUT_FAILURES = 3
    for _ in range(3):
        assert web_login(password="guess", REMOTE_ADDR="203.0.113.7")[1].status_code == 400
    r = web_login(REMOTE_ADDR="203.0.113.7")[1]
    assert r.status_code == 429 and r.json()["code"] == "account_locked"   # the guessing address is locked
    assert web_login(REMOTE_ADDR="198.51.100.20")[1].status_code == 200    # the owner, elsewhere, is not


def test_password_reset_clears_the_lock_and_signs_every_device_out(world, settings):
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    settings.LOGIN_LOCKOUT_FAILURES = 2
    phone, _ = web_login()
    for _ in range(2):
        web_login(password="guess")
    assert web_login()[1].status_code == 429
    new = "a-brand-new-passphrase-7"
    r = APIClient().post("/api/v1/auth/password/reset", {"uid": urlsafe_base64_encode(force_bytes(world.s1.pk)),
                         "token": default_token_generator.make_token(User.objects.get(pk=world.s1.pk)), "password": new}, format="json")
    assert r.status_code == 200
    assert phone.get("/api/v1/me").status_code == 401
    assert not LoginSession.objects.filter(user=world.s1, ended_at__isnull=True).exists()
    assert web_login(password=new)[1].status_code == 200


def test_password_change_signs_other_devices_out_and_keeps_this_one(world):
    other, _ = web_login()
    this, _ = web_login()
    this.get("/api/v1/auth/csrf")
    r = this.post("/api/v1/auth/password/change", {"current_password": PW, "new_password": "another-long-passphrase-3"}, format="json")
    assert r.status_code == 204
    assert this.get("/api/v1/me").status_code == 200 and other.get("/api/v1/me").status_code == 401
    alive = LoginSession.objects.filter(user=world.s1, ended_at__isnull=True)
    assert alive.count() == 1 and alive.get().session_key == this.cookies["sessionid"].value


def test_successful_sign_ins_from_one_network_are_not_limited(world, monkeypatch):
    """A class signing in together behind one router (audit C1): only failed attempts count towards the limit."""
    monkeypatch.setattr(LoginFailureThrottle, "THROTTLE_RATES", {"login_failures": "3/min"})
    users = [make_user(f"class{i}@x.test") for i in range(12)]
    for u in users:
        assert web_login(u.email, REMOTE_ADDR="192.0.2.1")[1].status_code == 200
    for _ in range(3):
        assert web_login("s1@x.test", "wrong", REMOTE_ADDR="192.0.2.1")[1].status_code == 400
    r = web_login("s2@x.test", REMOTE_ADDR="192.0.2.1")[1]
    assert r.status_code == 429 and r.json()["code"] == "throttled"
    assert web_login("s2@x.test", REMOTE_ADDR="192.0.2.99")[1].status_code == 200


# ---- CSRF failures are told apart from refusals (C7) -------------------------------------------
def test_csrf_failure_has_its_own_code(world):
    c = APIClient(enforce_csrf_checks=True)
    web_login(client=c)
    r = c.post("/api/v1/auth/password/change", {"current_password": PW, "new_password": "x"}, format="json")
    assert r.status_code == 403 and r.json()["code"] == "csrf_failed"
    r = APIClient().get("/api/v1/admin/users", HTTP_AUTHORIZATION="")
    assert r.json()["code"] != "csrf_failed"
