"""Google OAuth endpoints — auth v2 two-step flow.

1. Front end does the Google dance → holds an ID token.
2. POST /api/auth/oauth/google {id_token} → backend verifies, returns
   a short-lived oauth_pending JWT plus email + full_name. NO user is
   created yet.
3. POST /api/auth/oauth/complete {oauth_pending_token, phone_number} →
   backend validates the phone, creates the user via create_oauth_user
   (email verified by Google, phone required at signup), and issues the
   real JWT.

No `from __future__ import annotations` — RoleBearer + functools.wraps
+ stringified annotations breaks at decoration time.
"""
from datetime import timedelta

import jwt
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.users.auth import issue_token
from apps.users.models import Role, User
from apps.users.services.exceptions import OAuthError
from apps.users.services.oauth import verify_google_id_token

oauth_router = Router(tags=["auth-oauth"])

_OAUTH_PENDING_TTL_MINUTES = 10
_OAUTH_PENDING_ALGORITHM = "HS256"


# --- Schemas ---


class GoogleSigninIn(Schema):
    id_token: str


class OAuthPendingOut(Schema):
    oauth_pending_token: str
    email: str
    full_name: str
    expires_at: str


class OAuthCompleteIn(Schema):
    oauth_pending_token: str
    phone_number: str
    full_name: str | None = None


class OAuthUserOut(Schema):
    id: int
    email: str
    phone_number: str
    handle: str | None
    full_name: str
    role: str
    email_verified: bool


class OAuthCompleteOut(Schema):
    access_token: str
    token_type: str = "bearer"
    expires_at: str
    user: OAuthUserOut


# --- Helpers ---


def _issue_oauth_pending_token(email: str, full_name: str) -> tuple[str, str]:
    """Short-lived JWT proving the Google flow succeeded for ``email``."""
    now = timezone.now()
    exp = now + timedelta(minutes=_OAUTH_PENDING_TTL_MINUTES)
    payload = {
        "oauth_pending": True,
        "email": email,
        "full_name": full_name,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(
        payload, settings.JWT_SECRET, algorithm=_OAUTH_PENDING_ALGORITHM
    )
    return token, exp.isoformat()


def _decode_oauth_pending_token(token: str) -> dict:
    try:
        payload = jwt.decode(
            token, settings.JWT_SECRET, algorithms=[_OAUTH_PENDING_ALGORITHM]
        )
    except jwt.ExpiredSignatureError:
        raise HttpError(401, "oauth session expired") from None
    except jwt.InvalidTokenError:
        raise HttpError(401, "invalid oauth session token") from None

    if not payload.get("oauth_pending"):
        raise HttpError(401, "not an oauth pending token")
    if not payload.get("email"):
        raise HttpError(401, "oauth token missing email")
    return payload


def _validate_phone(raw: str) -> str:
    phone = (raw or "").strip()
    if not phone.startswith("+") or len(phone) < 10:
        raise HttpError(400, "phone_number must be E.164 format, e.g. +2348012345678")
    return phone


# --- Endpoints ---


@oauth_router.post("/google", response={200: OAuthPendingOut})
def google_signin(request, payload: GoogleSigninIn):
    """Verify a Google ID token. Return a pending token — no user created."""
    try:
        claims = verify_google_id_token(payload.id_token)
    except OAuthError as exc:
        raise HttpError(401, str(exc)) from exc

    email = claims["email"]
    full_name = claims.get("full_name", "")

    # If a verified user with this email already exists, they must log in
    # with /api/auth/login (they have a password) — do not merge silently.
    existing = User.objects.filter(email__iexact=email).first()
    if existing is not None and not existing.is_active:
        raise HttpError(403, "account is inactive — contact support")
    if existing is not None and existing.email_verified_at is not None:
        raise HttpError(
            409,
            "this Google account is already linked to a MarriGold user. "
            "Sign in with your email and password instead.",
        )

    token, expires_at = _issue_oauth_pending_token(email, full_name)
    return OAuthPendingOut(
        oauth_pending_token=token,
        email=email,
        full_name=full_name,
        expires_at=expires_at,
    )


@oauth_router.post("/complete", response={200: OAuthCompleteOut})
def google_complete(request, payload: OAuthCompleteIn):
    """Complete Google signup with the dispatch phone. Creates the user."""
    claims = _decode_oauth_pending_token(payload.oauth_pending_token)
    email = claims["email"]
    full_name = (
        (payload.full_name or "").strip() or claims.get("full_name", "")
    )
    phone = _validate_phone(payload.phone_number)

    if User.objects.filter(phone_number=phone).exists():
        raise HttpError(409, "phone number already registered")
    if User.objects.filter(email__iexact=email).exists():
        raise HttpError(
            409, "email already registered — sign in with password instead"
        )

    try:
        with transaction.atomic():
            user = User.objects.create_oauth_user(
                email=email,
                phone_number=phone,
                full_name=full_name,
                role=Role.CUSTOMER,
            )
    except IntegrityError:
        # Race on unique email/phone — re-report cleanly.
        raise HttpError(
            409, "email or phone number already registered"
        ) from None

    token, expires_at = issue_token(user)
    return OAuthCompleteOut(
        access_token=token,
        expires_at=expires_at.isoformat(),
        user=OAuthUserOut(
            id=user.id,
            email=user.email,
            phone_number=user.phone_number,
            handle=user.handle,
            full_name=user.full_name,
            role=user.role,
            email_verified=user.email_verified_at is not None,
        ),
    )