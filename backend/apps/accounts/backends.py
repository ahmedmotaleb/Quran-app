"""Email sign-in that does not depend on how the address was typed (audit B6, C9).

Addresses are stored lowercase (User.save), but a phone keyboard can add a capital letter, a space or an invisible
direction mark (Arabic text pasted next to the address). Those are removed before the lookup, and the lookup ignores
case, so an account whose address was ever stored differently (a row written outside User.save) still signs in.
"""
from __future__ import annotations

import re

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied

# Zero-width characters, direction marks and embeddings, BOM, non-breaking space.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿ ]")


def normalize_email(value: str) -> str:
    return _INVISIBLE.sub("", value or "").strip().lower()


class EmailBackend(ModelBackend):
    """Authenticates by email (case-insensitive, cleaned). A failure stops here: Django's ModelBackend, listed after
    this one only so that older sessions naming it keep working, never hashes the same password a second time."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        email = normalize_email(username or kwargs.get(User.USERNAME_FIELD) or "")
        if not email or password is None:
            raise PermissionDenied
        user = User._default_manager.filter(email__iexact=email).first()
        if user is None:
            User().set_password(password)  # same work as a wrong password: no timing difference for unknown addresses
            raise PermissionDenied
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        raise PermissionDenied
