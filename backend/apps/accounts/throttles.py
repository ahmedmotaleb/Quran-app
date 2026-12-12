"""Sign-in rate limit that counts FAILED attempts only (audit C1).

The previous `auth` limit (10/min per address) also counted successful sign-ins, so a class signing in together behind
one school or home router was refused. Successful sign-ins now pass through; wrong passwords from one address are
limited to THROTTLE_LOGIN_FAILURES. A generous flood guard (`login` scope) still applies to every request.
"""
from __future__ import annotations

from rest_framework.throttling import SimpleRateThrottle


class LoginFailureThrottle(SimpleRateThrottle):
    scope = "login_failures"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}

    def allow_request(self, request, view):
        """Refuse only when this address already has too many failures; a request is not counted by itself."""
        if self.rate is None:
            return True
        self.key = self.get_cache_key(request, view)
        self.history = self.cache.get(self.key, [])
        self.now = self.timer()
        while self.history and self.history[-1] <= self.now - self.duration:
            self.history.pop()
        if len(self.history) >= self.num_requests:
            return self.throttle_failure()
        return True

    @classmethod
    def record(cls, request) -> None:
        """Count one failed sign-in from this request's address."""
        t = cls()
        if t.rate is None:
            return
        key = t.get_cache_key(request, None)
        now = t.timer()
        history = [h for h in t.cache.get(key, []) if h > now - t.duration]
        history.insert(0, now)
        t.cache.set(key, history, t.duration)
