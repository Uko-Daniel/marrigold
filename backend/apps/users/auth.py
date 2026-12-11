"""JWT issuing/verification and role-gated Ninja auth.

`RoleBearer(*roles)` is the only auth class used by the app.

- ``RoleBearer()`` — any authenticated active user.
- ``RoleBearer("owner")`` — active user with role "owner".
- ``RoleBearer("owner", "manager")`` — any of the listed roles.

The old ``auth_bearer`` + ``require_roles`` pair was removed in Stage 5H
because ``functools.wraps`` combined with ``from __future__ import annotations``
created a NameError at decoration time in any module that used role gating.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import Any

import jwt
from django.conf import settings
from django.http import HttpRequest
from ninja.errors import HttpError
from ninja.security import HttpBearer

from .models import User


def issue_token(user: User) -> tuple[str, datetime]:
    """Mint a signed JWT for ``user``. Returns ``(token, expires_at_utc)``."""
    now = datetime.now(tz=dt_timezone.utc)
    exp = now + timedelta(days=settings.JWT_TTL_DAYS)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "phone": user.phone_number,
        "role": user.role,
        "token_version": user.token_version,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return token, exp


def decode_token(token: str) -> dict[str, Any]:
    """Decode and verify a JWT. Raises ``HttpError(401)`` on any failure."""
    try:
        return jwt.decode(
            token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM]
        )
    except jwt.ExpiredSignatureError:
        raise HttpError(401, "token expired") from None
    except jwt.InvalidTokenError:
        raise HttpError(401, "invalid token") from None


class RoleBearer(HttpBearer):
    """Bearer auth with optional role gate."""

    def __init__(self, *allowed_roles: str) -> None:
        super().__init__()
        self.allowed_roles = allowed_roles

    def authenticate(self, request: HttpRequest, token: str) -> User | None:
        payload = decode_token(token)

        # Reject non-session tokens.
        if payload.get("oauth_pending") or payload.get("phone_change_pending"):
            raise HttpError(
                401, "session token cannot be used for API access"
            )

        user_id = payload.get("sub")
        if not user_id:
            raise HttpError(401, "invalid token payload")
        try:
            user = User.objects.get(pk=user_id)
        except (User.DoesNotExist, ValueError, TypeError):
            raise HttpError(401, "user not found") from None
        if not user.is_active:
            raise HttpError(401, "user inactive")

        if payload.get("token_version", 0) != user.token_version:
            raise HttpError(
                401, "session invalidated — please log in again"
            )

        # New: email must be verified for every authenticated call.
        # Staff/OAuth users are auto-verified at creation; only signup-flow
        # customers reach this branch unverified.
        if user.email_verified_at is None:
            raise HttpError(
                403, "email verification required — check your inbox"
            )

        if self.allowed_roles and user.role not in self.allowed_roles:
            raise HttpError(403, "forbidden for this role")
        return user