"""Sliding sign-in sessions (owner decision, 12 Dec 2026: "log in roughly once a month, not on every visit").

Learners' app (Django's session cookie):
- the session ends after SESSION_COOKIE_AGE (30 days) WITHOUT USE: every use pushes the end forward;
- it also ends SESSION_ABSOLUTE_MAX_AGE (90 days) after the sign-in, however often it is used;
- the expiry is written at most once per SESSION_RENEW_INTERVAL (a day), not on every request.

Admin portal (its own cookie, authentication.ADMIN_COOKIE): the same rules over ADMIN_SESSION_AGE (7 days).

The sign-in time is kept in the session (LOGIN_AT, Unix seconds). A session created before this module existed has none:
its 90 days count from the first time it is seen here. Logging out, a password change (session hash) and suspension
still end a session immediately, as before.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone as dt_tz

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

log = logging.getLogger(__name__)

LOGIN_AT = "halqa_login_at"
EXPIRY_KEY = "_session_expiry"  # where Django keeps a session's own expiry


def _now() -> float:
    return datetime.now(dt_tz.utc).timestamp()


def _stored_expiry(session) -> float | None:
    """The session's explicit expiry (Unix seconds), or None when it has none we can read (older sessions)."""
    v = session.get(EXPIRY_KEY)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v).timestamp()
        except ValueError:
            return None
    return None


def _target(session, *, age: int, now: float) -> float | None:
    """The new end (Unix seconds) when the session is due for renewal, else None. Only reads the session."""
    started = session.get(LOGIN_AT)
    started = started if isinstance(started, (int, float)) else now  # an older session: its window starts now
    hard_end = started + settings.SESSION_ABSOLUTE_MAX_AGE
    target = min(now + age, hard_end)
    if target <= now:
        return None  # past the absolute limit: never extended (the stored expiry ends it)
    current = _stored_expiry(session)
    if current is not None and current <= hard_end and target - current < settings.SESSION_RENEW_INTERVAL:
        return None  # renewed recently enough
    return target


def renew(session, *, age: int, now: float | None = None) -> bool:
    """Push the session's end to min(now + age, sign-in + absolute limit) when it is due. True when changed."""
    now = _now() if now is None else now
    target = _target(session, age=age, now=now)
    if target is None:
        return False
    if not isinstance(session.get(LOGIN_AT), (int, float)):
        session[LOGIN_AT] = int(now)
    session.set_expiry(datetime.fromtimestamp(target, dt_tz.utc))
    return True


@receiver(user_logged_in)
def _mark_sign_in(sender, request, user, **kwargs):
    """Every web sign-in (password, Google/Apple/Microsoft, invitation, sign-up) starts a new 90-day window."""
    session = getattr(request, "session", None)
    if session is not None:
        session[LOGIN_AT] = int(_now())
        renew(session, age=settings.SESSION_COOKIE_AGE)


def start_admin(store) -> None:
    """A new admin-portal session: its sign-in time and first expiry."""
    store[LOGIN_AT] = int(_now())
    renew(store, age=settings.ADMIN_SESSION_AGE)


def _renew_admin_portal(request, response) -> None:
    from django.contrib.sessions.backends.db import SessionStore

    from .authentication import ADMIN_COOKIE

    seen = getattr(request, "_halqa_admin_session", None)
    if seen is None:
        return
    # Decide on the copy read during authentication (no extra query on most requests)…
    if _target(seen, age=settings.ADMIN_SESSION_AGE, now=_now()) is None:
        return
    # …then update a fresh copy, so a change made during the request (password change: new hash; sign-out: deleted)
    # is never overwritten or brought back.
    fresh = SessionStore(session_key=seen.session_key)
    data = fresh.load()
    if not data or SESSION_KEY not in data or fresh.session_key is None:
        return
    renew(fresh, age=settings.ADMIN_SESSION_AGE)
    fresh.save()
    response.set_cookie(ADMIN_COOKIE, fresh.session_key, max_age=fresh.get_expiry_age(), httponly=True,
                        secure=settings.SESSION_COOKIE_SECURE, samesite="Lax", path="/")


class SlidingSessionMiddleware:
    """Runs inside SessionMiddleware, so a renewed learner session is saved and its cookie re-sent by Django."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            session = getattr(request, "session", None)
            if session is not None and (settings.SESSION_COOKIE_NAME in request.COOKIES or session.modified):
                if session.get(SESSION_KEY):
                    renew(session, age=settings.SESSION_COOKIE_AGE)
            _renew_admin_portal(request, response)
        except Exception:  # noqa: BLE001 — renewal must never break a request; the session simply is not extended
            log.exception("session_renew_failed")
        return response
