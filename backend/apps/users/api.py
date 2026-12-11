"""Authentication endpoints — email-first identity (auth v2).

Flow overview:
- Customer signup: POST /signup → email code → POST /verify-email → JWT.
- Customer login: POST /login {email, password} → JWT (requires verified email).
- Password reset: POST /password-reset/request → email code → /confirm.
- Phone change: POST /phone/change/request (email code) → /confirm.
- Staff: created via create_superuser/create_user in admin or shell;
  email auto-verified at creation. Same /login.

No `from __future__ import annotations` in this module — RoleBearer +
functools.wraps + stringified annotations = NameError at decoration.
"""
import logging
from datetime import timedelta

import jwt
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from .auth import RoleBearer, issue_token
from .models import OTPCode, OTPPurpose, User
from .services.otp import check_code, generate_code, hash_code
from apps.core.services.rate_limit import enforce_rate_limit
from apps.notifications.services.exceptions import NotificationDeliveryError
from apps.notifications.services.notifications import send_email_code


logger = logging.getLogger(__name__)

auth_router = Router(tags=["auth"])


# ===========================================================================
# Schemas
# ===========================================================================


class SignupIn(Schema):
    email: str
    password: str
    phone_number: str
    full_name: str


class VerifyEmailIn(Schema):
    email: str
    code: str


class LoginIn(Schema):
    email: str
    password: str


class PasswordChangeIn(Schema):
    current_password: str | None = None
    new_password: str


class PasswordResetRequestIn(Schema):
    email: str


class PasswordResetConfirmIn(Schema):
    email: str
    code: str
    new_password: str


class PhoneChangeRequestIn(Schema):
    new_phone_number: str


class PhoneChangeRequestOut(Schema):
    change_token: str
    expires_at: str
    message: str = "verification code sent to your email"


class PhoneChangeConfirmIn(Schema):
    change_token: str
    new_phone_number: str
    code: str


class UserOut(Schema):
    id: int
    email: str
    phone_number: str
    handle: str | None
    full_name: str
    role: str
    email_verified: bool


class AuthOut(Schema):
    access_token: str
    token_type: str = "bearer"
    expires_at: str
    user: UserOut


class PasswordChangeOut(AuthOut):
    message: str = "password updated"


class MessageOut(Schema):
    message: str


# ===========================================================================
# Helpers
# ===========================================================================


_PHONE_CHANGE_PENDING_TTL_MINUTES = 10


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        phone_number=user.phone_number,
        handle=user.handle,
        full_name=user.full_name,
        role=user.role,
        email_verified=user.email_verified_at is not None,
    )


def _auth_response(user: User) -> AuthOut:
    token, expires_at = issue_token(user)
    return AuthOut(
        access_token=token,
        expires_at=expires_at.isoformat(),
        user=_user_out(user),
    )


def _validate_signup_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise HttpError(400, "invalid email address")
    return email


def _validate_signup_phone(raw: str) -> str:
    phone = (raw or "").strip()
    if not phone.startswith("+") or len(phone) < 10:
        raise HttpError(400, "phone_number must be E.164 format, e.g. +2348012345678")
    return phone


def _void_pending_email_codes(email: str, purpose: str) -> None:
    OTPCode.objects.filter(
        email=email,
        purpose=purpose,
        consumed_at__isnull=True,
    ).update(consumed_at=timezone.now())


def _issue_phone_change_token(user_id: int, new_phone: str) -> tuple[str, str]:
    now = timezone.now()
    exp = now + timedelta(minutes=_PHONE_CHANGE_PENDING_TTL_MINUTES)
    payload = {
        "sub": str(user_id),
        "phone_change_pending": True,
        "new_phone": new_phone,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")
    return token, exp.isoformat()


def _decode_phone_change_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HttpError(401, "phone change session expired") from None
    except jwt.InvalidTokenError:
        raise HttpError(401, "invalid phone change token") from None
    if not payload.get("phone_change_pending"):
        raise HttpError(401, "not a phone change token")
    if not payload.get("new_phone"):
        raise HttpError(401, "invalid phone change token")
    return payload


# ===========================================================================
# Signup + email verification
# ===========================================================================


@auth_router.post("/signup", response={201: MessageOut})
def signup(request, payload: SignupIn):
    email = _validate_signup_email(payload.email)
    phone = _validate_signup_phone(payload.phone_number)
    full_name = (payload.full_name or "").strip()

    enforce_rate_limit(
        f"signup:phone:{phone}",
        window_seconds=30 * 24 * 60 * 60,
        max_attempts=10,   # was 3 — headroom for failed-email retries
    )
    enforce_rate_limit(
        f"signup:email:{email}",
        window_seconds=60 * 60,
        max_attempts=5,
    )

    existing = User.objects.filter(email__iexact=email).first()
    if existing is not None and existing.email_verified_at is not None:
        raise HttpError(400, "email already registered")

    phone_owner = User.objects.filter(phone_number=phone).first()
    if phone_owner is not None and (
        existing is None or phone_owner.pk != existing.pk
    ):
        raise HttpError(400, "phone number already registered")

    try:
        validate_password(payload.password, user=existing)
    except ValidationError as exc:
        raise HttpError(400, "; ".join(exc.messages))

    # Atomic-with-raise: commit user + OTP, exit cleanly, then raise if
    # the email failed. The user row survives — they can retry /signup
    # with the same email to resend, which re-arms the existing unverified
    # account (existing.email_verified_at is None branch).
    email_failed = False
    with transaction.atomic():
        if existing is None:
            user = User.objects.create_user(
                email=email,
                password=payload.password,
                phone_number=phone,
                full_name=full_name,
            )
        else:
            user = existing
            user.set_password(payload.password)
            user.phone_number = phone
            user.full_name = full_name
            user.save(update_fields=["password", "phone_number", "full_name"])

        _void_pending_email_codes(email, OTPPurpose.EMAIL_VERIFY)
        code = generate_code()
        OTPCode.objects.create(
            user=user,
            email=email,
            code_hash=hash_code(code),
            purpose=OTPPurpose.EMAIL_VERIFY,
            expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
        )

        try:
            send_email_code(
                email, code,
                purpose="verify",
                ttl_minutes=settings.OTP_TTL_MINUTES,
            )
        except NotificationDeliveryError as exc:
            logger.warning("signup email failed for %s: %s", email, exc)
            email_failed = True

    if email_failed:
        raise HttpError(
            502,
            "account created but verification email failed; "
            "retry signup with the same email to resend the code",
        )

    return 201, MessageOut(message="verification email sent")

@auth_router.post("/verify-email", response=AuthOut)
def verify_email(request, payload: VerifyEmailIn):
    email = _validate_signup_email(payload.email)

    enforce_rate_limit(
        f"verify-email:{email}",
        window_seconds=15 * 60,
        max_attempts=10,
    )

    otp = (
        OTPCode.objects.filter(
            email=email,
            purpose=OTPPurpose.EMAIL_VERIFY,
            consumed_at__isnull=True,
        )
        .order_by("-created_at")
        .first()
    )
    if otp is None or otp.is_expired:
        raise HttpError(400, "invalid or expired code")
    if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
        raise HttpError(400, "too many attempts; request a new code")

    if not check_code(payload.code, otp.code_hash):
        otp.attempts += 1
        otp.save(update_fields=["attempts"])
        raise HttpError(400, "invalid or expired code")

    otp.mark_consumed()

    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        # Should be unreachable: OTP has user FK. But defend anyway.
        raise HttpError(400, "invalid or expired code")
    if not user.is_active:
        raise HttpError(403, "account is inactive")

    if user.email_verified_at is None:
        with transaction.atomic():
            user.email_verified_at = timezone.now()
            user.save(update_fields=["email_verified_at"])

    return _auth_response(user)


# ===========================================================================
# Login
# ===========================================================================


@auth_router.post("/login", response=AuthOut)
def login(request, payload: LoginIn):
    email = (payload.email or "").strip().lower()

    enforce_rate_limit(
        f"login:{email}",
        window_seconds=15 * 60,
        max_attempts=5,
    )

    user = User.objects.filter(email__iexact=email).first()
    if not user or not user.has_usable_password():
        # Burn a check to avoid timing-based user-existence leak.
        check_code("dummy", "pbkdf2_sha256$600000$xxxxxxxx$yyyyyyyy")
        raise HttpError(401, "invalid credentials")

    if not user.check_password(payload.password):
        raise HttpError(401, "invalid credentials")
    if not user.is_active:
        raise HttpError(403, "account is inactive")
    if user.email_verified_at is None:
        raise HttpError(403, "email verification required — check your inbox")

    return _auth_response(user)


# ===========================================================================
# Password change (authenticated)
# ===========================================================================


@auth_router.post("/password", auth=RoleBearer(), response=PasswordChangeOut)
def password_change(request, payload: PasswordChangeIn):
    from apps.core.enums import NotificationKind
    from apps.notifications.services.notifications import notify_async

    user: User = request.auth

    enforce_rate_limit(
        f"password-change:{user.id}",
        window_seconds=15 * 60,
        max_attempts=5,
    )

    if user.has_usable_password():
        if not payload.current_password:
            raise HttpError(400, "current_password is required")
        if not user.check_password(payload.current_password):
            raise HttpError(400, "current_password is incorrect")

    try:
        validate_password(payload.new_password, user=user)
    except ValidationError as exc:
        raise HttpError(400, "; ".join(exc.messages)) from None

    with transaction.atomic():
        user.set_password(payload.new_password)
        user.token_version += 1
        user.save(update_fields=["password", "token_version"])

        _user = user
        transaction.on_commit(
            lambda u=_user: notify_async(
                u,
                NotificationKind.PASSWORD_CHANGED,
                context={"email": u.email},
            )
        )

    token, expires_at = issue_token(user)
    return PasswordChangeOut(
        access_token=token,
        expires_at=expires_at.isoformat(),
        user=_user_out(user),
    )


# ===========================================================================
# Password reset (unauthenticated)
# ===========================================================================


@auth_router.post("/password-reset/request", response=MessageOut)
def password_reset_request(request, payload: PasswordResetRequestIn):
    email = (payload.email or "").strip().lower()

    enforce_rate_limit(
        f"password-reset:{email}",
        window_seconds=15 * 60,
        max_attempts=3,
    )

    user = User.objects.filter(
        email__iexact=email, email_verified_at__isnull=False,
    ).first()

    if user is not None:
        with transaction.atomic():
            _void_pending_email_codes(email, OTPPurpose.PASSWORD_RESET)
            code = generate_code()
            OTPCode.objects.create(
                user=user,
                email=email,
                code_hash=hash_code(code),
                purpose=OTPPurpose.PASSWORD_RESET,
                expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
            )
            try:
                send_email_code(
                    email, code,
                    purpose="password_reset",
                    ttl_minutes=settings.OTP_TTL_MINUTES,
                )
            except NotificationDeliveryError as exc:
                logger.warning("password reset email failed for %s: %s", email, exc)

    # Always return 200 — enumeration-safe.
    return MessageOut(
        message="if that email is registered, a reset code has been sent"
    )


@auth_router.post("/password-reset/confirm", response=MessageOut)
def password_reset_confirm(request, payload: PasswordResetConfirmIn):
    email = (payload.email or "").strip().lower()

    enforce_rate_limit(
        f"password-reset-confirm:{email}",
        window_seconds=15 * 60,
        max_attempts=10,
    )

    otp = (
        OTPCode.objects.filter(
            email=email,
            purpose=OTPPurpose.PASSWORD_RESET,
            consumed_at__isnull=True,
        )
        .order_by("-created_at")
        .first()
    )
    if otp is None or otp.is_expired:
        raise HttpError(400, "invalid or expired code")
    if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
        raise HttpError(400, "too many attempts; request a new code")

    if not check_code(payload.code, otp.code_hash):
        otp.attempts += 1
        otp.save(update_fields=["attempts"])
        raise HttpError(400, "invalid or expired code")

    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        raise HttpError(400, "invalid or expired code")

    try:
        validate_password(payload.new_password, user=user)
    except ValidationError as exc:
        raise HttpError(400, "; ".join(exc.messages))

    otp.mark_consumed()

    with transaction.atomic():
        user.set_password(payload.new_password)
        user.token_version += 1
        user.save(update_fields=["password", "token_version"])

    return MessageOut(message="password updated")


# ===========================================================================
# Phone change (authenticated) — email-verified, single code
# ===========================================================================


@auth_router.post(
    "/phone/change/request",
    auth=RoleBearer(),
    response=PhoneChangeRequestOut,
)
def phone_change_request(request, payload: PhoneChangeRequestIn):
    user: User = request.auth
    new_phone = (payload.new_phone_number or "").strip()

    if not new_phone.startswith("+") or len(new_phone) < 10:
        raise HttpError(400, "invalid phone number format")
    if new_phone == user.phone_number:
        raise HttpError(400, "new phone must differ from current phone")
    if User.objects.filter(phone_number=new_phone).exists():
        raise HttpError(409, "phone number already registered")

    enforce_rate_limit(
        f"phone-change:{user.id}",
        window_seconds=10 * 60,
        max_attempts=3,
    )

    code = generate_code()
    with transaction.atomic():
        _void_pending_email_codes(user.email, OTPPurpose.PHONE_CHANGE)
        OTPCode.objects.create(
            user=user,
            email=user.email,
            code_hash=hash_code(code),
            purpose=OTPPurpose.PHONE_CHANGE,
            expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
        )
        try:
            send_email_code(
                user.email, code,
                purpose="phone_change",
                ttl_minutes=settings.OTP_TTL_MINUTES,
            )
        except NotificationDeliveryError as exc:
            raise HttpError(502, "could not send verification email") from exc

    token, exp_iso = _issue_phone_change_token(user.pk, new_phone)
    return PhoneChangeRequestOut(change_token=token, expires_at=exp_iso)


@auth_router.post(
    "/phone/change/confirm",
    auth=RoleBearer(),
    response=AuthOut,
)
def phone_change_confirm(request, payload: PhoneChangeConfirmIn):
    user: User = request.auth
    claims = _decode_phone_change_token(payload.change_token)

    if str(claims.get("sub", "")) != str(user.id):
        raise HttpError(401, "change token does not match current user")

    new_phone = claims["new_phone"]
    if new_phone != (payload.new_phone_number or "").strip():
        raise HttpError(400, "phone number does not match pending change")

    otp = (
        OTPCode.objects.filter(
            user=user,
            purpose=OTPPurpose.PHONE_CHANGE,
            consumed_at__isnull=True,
        )
        .order_by("-created_at")
        .first()
    )
    if otp is None or otp.is_expired:
        raise HttpError(400, "invalid or expired code")
    if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
        raise HttpError(400, "too many attempts; request a new code")

    if not check_code(payload.code, otp.code_hash):
        otp.attempts += 1
        otp.save(update_fields=["attempts"])
        raise HttpError(400, "invalid or expired code")

    if (
        User.objects
        .filter(phone_number=new_phone)
        .exclude(pk=user.pk)
        .exists()
    ):
        raise HttpError(409, "phone number already registered")

    otp.mark_consumed()

    try:
        with transaction.atomic():
            locked = User.objects.select_for_update().get(pk=user.pk)
            locked.phone_number = new_phone
            locked.token_version += 1
            locked.save(update_fields=["phone_number", "token_version"])
    except IntegrityError:
        raise HttpError(409, "phone number already registered") from None

    return _auth_response(locked)


# ===========================================================================
# Deprecated — OTP login endpoints return 410 Gone
# ===========================================================================


@auth_router.post("/otp/request", response=MessageOut)
def otp_request_deprecated(request):
    raise HttpError(
        410,
        "OTP login is deprecated. Use /api/auth/signup and /api/auth/login.",
    )


@auth_router.post("/otp/verify", response=MessageOut)
def otp_verify_deprecated(request):
    raise HttpError(
        410,
        "OTP login is deprecated. Use /api/auth/signup and /api/auth/login.",
    )