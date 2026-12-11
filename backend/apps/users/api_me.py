"""Customer/any-user profile and address endpoints.

All routes require auth. No `from __future__ import annotations` here —
`require_roles`'s functools.wraps + Ninja's eager annotation resolution
breaks with stringified annotations (see diagnostics.py for the original bug).
"""
import re
from datetime import timedelta

import jwt
from django.conf import settings
from django.db.models import Q, Sum
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.http import HttpResponse
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.users.auth import RoleBearer, issue_token
from apps.users.models import Address, OTPCode, OTPPurpose, User
from apps.users.services.otp import check_code, generate_code, hash_code
from apps.zones.models import Zone
from apps.core.services.rate_limit import enforce_rate_limit
from apps.notifications.services.exceptions import NotificationDeliveryError
from apps.notifications.services.notifications import send_email_code

from apps.chopsmart.models import CoinLot, CoinTransaction, CoinWallet
from apps.chopsmart.services.coins import _compute_available_kobo, get_or_create_wallet
from apps.core.enums import CoinKind, CoinTransactionKind

me_router = Router(tags=["me"])

_ANY_AUTH = RoleBearer()

_HANDLE_RE = re.compile(r"^[a-z0-9_-]{3,30}$")
_EMAIL_CHANGE_PENDING_TTL_MINUTES = 10


# --- Schemas ---


class UserProfileOut(Schema):
    id: int
    phone_number: str
    handle: str | None
    full_name: str
    email: str
    role: str


class EmailChangeConfirmOut(Schema):
    access_token: str
    token_type: str = "bearer"
    expires_at: str
    user: UserProfileOut


class UserUpdateIn(Schema):
    full_name: str | None = None
    handle: str | None = None


class AddressOut(Schema):
    id: int
    label: str
    kind: str
    zone_id: int | None
    zone_name: str | None
    street: str
    landmark: str
    lat: float | None
    lng: float | None
    is_default: bool


class AddressCreateIn(Schema):
    label: str
    kind: str
    zone_id: int | None = None
    street: str = ""
    landmark: str = ""
    lat: float | None = None
    lng: float | None = None
    is_default: bool = False


class AddressUpdateIn(Schema):
    label: str | None = None
    kind: str | None = None
    zone_id: int | None = None
    street: str | None = None
    landmark: str | None = None
    lat: float | None = None
    lng: float | None = None
    is_default: bool | None = None


class EmailChangeRequestIn(Schema):
    new_email: str


class EmailChangeRequestOut(Schema):
    change_token: str
    expires_at: str
    message: str = "verification code sent to the new email"


class EmailChangeConfirmIn(Schema):
    change_token: str
    new_email: str
    code: str


# --- Helpers ---


def _user_out(user: User) -> UserProfileOut:
    return UserProfileOut(
        id=user.id,
        phone_number=user.phone_number,
        handle=user.handle,
        full_name=user.full_name,
        email=user.email,
        role=user.role,
    )


def _address_out(address: Address) -> AddressOut:
    return AddressOut(
        id=address.id,
        label=address.label,
        kind=address.kind,
        zone_id=address.zone_id,
        zone_name=address.zone.name if address.zone_id else None,
        street=address.street,
        landmark=address.landmark,
        lat=address.lat,
        lng=address.lng,
        is_default=address.is_default,
    )


def _validate_handle(user: User, raw: str) -> str:
    h = raw.strip().lower()
    if not _HANDLE_RE.fullmatch(h):
        raise HttpError(
            400, "handle must be 3-30 characters: a-z, 0-9, underscore, hyphen"
        )
    if User.objects.filter(handle=h).exclude(pk=user.pk).exists():
        raise HttpError(400, f"handle '{h}' is already taken")
    return h


def _validate_address(kind: str, zone_id: int | None, street: str) -> None:
    if kind == "campus":
        if zone_id is None:
            raise HttpError(400, "campus address requires zone_id")
        if not Zone.objects.filter(pk=zone_id, is_active=True).exists():
            raise HttpError(400, "zone not found or inactive")
    elif kind == "off_campus":
        if not street.strip():
            raise HttpError(400, "off-campus address requires a non-empty street")
    else:
        raise HttpError(400, f"invalid kind '{kind}'")


# --- Profile ---


@me_router.get("", auth=_ANY_AUTH, response=UserProfileOut)
def get_me(request):
    return _user_out(request.auth)


@me_router.patch("", auth=_ANY_AUTH, response=UserProfileOut)
def update_me(request, payload: UserUpdateIn):
    user = request.auth
    data = payload.model_dump(exclude_unset=True)
    update_fields: list[str] = []

    if "full_name" in data and data["full_name"] is not None:
        user.full_name = data["full_name"].strip()
        update_fields.append("full_name")

    if "handle" in data:
        raw = data["handle"]
        if raw is None or raw.strip() == "":
            user.handle = None
        else:
            user.handle = _validate_handle(user, raw)
        update_fields.append("handle")

    if update_fields:
        try:
            user.save(update_fields=update_fields)
        except IntegrityError:
            raise HttpError(400, "handle is already taken") from None

    return _user_out(user)


# --- Addresses ---


@me_router.get("/addresses", auth=_ANY_AUTH, response=list[AddressOut])
def list_my_addresses(request):
    qs = (
        Address.objects
        .filter(user=request.auth)
        .select_related("zone")
        .order_by("-is_default", "-created_at")
    )
    return [_address_out(a) for a in qs]


@me_router.post(
    "/addresses", auth=_ANY_AUTH, response={201: AddressOut}
)
def create_my_address(request, payload: AddressCreateIn):
    enforce_rate_limit(
        f"address-create:user:{request.auth.id}",
        window_seconds=10 * 60,
        max_attempts=5,
    )
    _validate_address(payload.kind, payload.zone_id, payload.street)

    with transaction.atomic():
        if payload.is_default:
            Address.objects.filter(
                user=request.auth, is_default=True
            ).update(is_default=False)

        address = Address.objects.create(
            user=request.auth,
            label=payload.label.strip(),
            kind=payload.kind,
            zone_id=payload.zone_id if payload.kind == "campus" else None,
            street=payload.street.strip() if payload.kind == "off_campus" else "",
            landmark=payload.landmark.strip(),
            lat=payload.lat,
            lng=payload.lng,
            is_default=payload.is_default,
        )

    address = Address.objects.select_related("zone").get(pk=address.pk)
    return 201, _address_out(address)


@me_router.patch(
    "/addresses/{address_id}", auth=_ANY_AUTH, response=AddressOut
)
def update_my_address(request, address_id: int, payload: AddressUpdateIn):
    address = (
        Address.objects
        .filter(pk=address_id, user=request.auth)
        .select_related("zone")
        .first()
    )
    if address is None:
        raise HttpError(404, "address not found")

    data = payload.model_dump(exclude_unset=True)

    merged_kind = data.get("kind", address.kind) or address.kind
    merged_zone_id = data["zone_id"] if "zone_id" in data else address.zone_id
    merged_street = data["street"] if "street" in data else address.street

    if "kind" in data and data["kind"] is not None and data["kind"] != address.kind:
        if data["kind"] == "campus" and "zone_id" not in data:
            merged_zone_id = None
        if data["kind"] == "off_campus" and "street" not in data:
            merged_street = ""

    if merged_kind == "campus":
        merged_street = ""
    elif merged_kind == "off_campus":
        merged_zone_id = None

    _validate_address(merged_kind, merged_zone_id, merged_street or "")

    with transaction.atomic():
        if "label" in data and data["label"] is not None:
            address.label = data["label"].strip()
        address.kind = merged_kind
        address.zone_id = merged_zone_id
        address.street = (merged_street or "").strip()
        if "landmark" in data and data["landmark"] is not None:
            address.landmark = data["landmark"].strip()
        if "lat" in data:
            address.lat = data["lat"]
        if "lng" in data:
            address.lng = data["lng"]
        if "is_default" in data and data["is_default"] is not None:
            if data["is_default"]:
                Address.objects.filter(
                    user=request.auth, is_default=True
                ).exclude(pk=address.pk).update(is_default=False)
            address.is_default = data["is_default"]
        address.save()

    address = Address.objects.select_related("zone").get(pk=address.pk)
    return _address_out(address)


@me_router.delete("/addresses/{address_id}", auth=_ANY_AUTH)
def delete_my_address(request, address_id: int):
    address = Address.objects.filter(pk=address_id, user=request.auth).first()
    if address is None:
        raise HttpError(404, "address not found")

    try:
        address.delete()
    except ProtectedError:
        raise HttpError(
            409,
            "address is referenced by an existing order; create a new address "
            "instead of deleting this one",
        ) from None

    return HttpResponse(status=204)


@me_router.post(
    "/addresses/{address_id}/default",
    auth=_ANY_AUTH,
    response=AddressOut,
)
def set_default_address(request, address_id: int):
    address = (
        Address.objects
        .filter(pk=address_id, user=request.auth)
        .select_related("zone")
        .first()
    )
    if address is None:
        raise HttpError(404, "address not found")

    with transaction.atomic():
        Address.objects.filter(
            user=request.auth, is_default=True
        ).exclude(pk=address.pk).update(is_default=False)
        if not address.is_default:
            address.is_default = True
            address.save(update_fields=["is_default", "updated_at"])

    address = Address.objects.select_related("zone").get(pk=address.pk)
    return _address_out(address)


# ---------------------------------------------------------------------------
# Email change — dedicated flow, mirrors phone change
# ---------------------------------------------------------------------------
#
# Email is the login identifier, so it must not be editable via PATCH /me.
# Flow:
#   1. Authenticated POST /email/change/request {new_email} → sends a code
#      to the NEW email (proves the user owns the new address).
#   2. Authenticated POST /email/change/confirm {change_token, new_email, code}
#      → verifies the code, updates email + email_verified_at=now, bumps
#      token_version, sends a notice to the OLD email, returns a fresh JWT.
#
# The current session proves account ownership; the code proves new-address
# ownership. The old email gets a "your email was changed" notice so a
# compromised-account attack is visible to the original owner.


def _issue_email_change_token(user_id: int, new_email: str) -> tuple[str, str]:
    now = timezone.now()
    exp = now + timedelta(minutes=_EMAIL_CHANGE_PENDING_TTL_MINUTES)
    payload = {
        "sub": str(user_id),
        "email_change_pending": True,
        "new_email": new_email,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")
    return token, exp.isoformat()


def _decode_email_change_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HttpError(401, "email change session expired") from None
    except jwt.InvalidTokenError:
        raise HttpError(401, "invalid email change token") from None
    if not payload.get("email_change_pending"):
        raise HttpError(401, "not an email change token")
    if not payload.get("new_email"):
        raise HttpError(401, "invalid email change token")
    return payload


@me_router.post(
    "/email/change/request",
    auth=_ANY_AUTH,
    response=EmailChangeRequestOut,
)
def email_change_request(request, payload: EmailChangeRequestIn):
    user: User = request.auth
    new_email = (payload.new_email or "").strip().lower()

    if not new_email or "@" not in new_email or "." not in new_email.split("@")[-1]:
        raise HttpError(400, "invalid email address")
    if new_email == user.email.lower():
        raise HttpError(400, "new email must differ from current email")
    if User.objects.filter(email__iexact=new_email).exists():
        raise HttpError(409, "email already registered")

    enforce_rate_limit(
        f"email-change:{user.id}",
        window_seconds=10 * 60,
        max_attempts=3,
    )

    code = generate_code()
    with transaction.atomic():
        OTPCode.objects.filter(
            email=new_email,
            purpose=OTPPurpose.EMAIL_VERIFY,
            consumed_at__isnull=True,
        ).update(consumed_at=timezone.now())

        OTPCode.objects.create(
            user=user,
            email=new_email,
            code_hash=hash_code(code),
            purpose=OTPPurpose.EMAIL_VERIFY,
            expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
        )
        try:
            send_email_code(
                new_email, code,
                purpose="verify",
                ttl_minutes=settings.OTP_TTL_MINUTES,
            )
        except NotificationDeliveryError as exc:
            raise HttpError(502, "could not send verification email") from exc

    token, exp_iso = _issue_email_change_token(user.pk, new_email)
    return EmailChangeRequestOut(change_token=token, expires_at=exp_iso)


@me_router.post(
    "/email/change/confirm",
    auth=_ANY_AUTH,
    response=EmailChangeConfirmOut,
)
def email_change_confirm(request, payload: EmailChangeConfirmIn):
    user: User = request.auth
    claims = _decode_email_change_token(payload.change_token)

    if str(claims.get("sub", "")) != str(user.id):
        raise HttpError(401, "change token does not match current user")

    new_email = claims["new_email"]
    if new_email != (payload.new_email or "").strip().lower():
        raise HttpError(400, "email does not match pending change")

    otp = (
        OTPCode.objects.filter(
            user=user,
            email=new_email,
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

    if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        raise HttpError(409, "email already registered")

    otp.mark_consumed()

    old_email = user.email
    try:
        with transaction.atomic():
            locked = User.objects.select_for_update().get(pk=user.pk)
            locked.email = new_email
            locked.email_verified_at = timezone.now()
            locked.token_version += 1
            locked.save(
                update_fields=["email", "email_verified_at", "token_version"]
            )
    except IntegrityError:
        raise HttpError(409, "email already registered") from None

    # Best-effort notice to the old address — never fail the request over it.
    try:
        from apps.notifications.services.providers import get_provider
        get_provider().send_email(
            old_email,
            "Your MarriGold email was changed",
            html=(
                f"<p>The email on your MarriGold account was changed to "
                f"<strong>{new_email}</strong>.</p>"
                f"<p>If this wasn't you, contact support immediately.</p>"
            ),
            text=(
                f"The email on your MarriGold account was changed to {new_email}.\n"
                f"If this wasn't you, contact support immediately."
            ),
        )
    except Exception:
        pass

    # Fresh JWT — the token_version bump invalidated the previous session token.
    token, expires_at = issue_token(locked)
    return EmailChangeConfirmOut(
        access_token=token,
        expires_at=expires_at.isoformat(),
        user=_user_out(locked),
    )
    
# ---------------------------------------------------------------------------
# Stage 10.0a — wallet read
# ---------------------------------------------------------------------------


# Friendly labels for customer-facing transaction history.
# Nothing here reveals admin identity, override reasons, internal notes,
# or raw processor references.
_GRANT_LABELS = {
    "topup": "Wallet top-up",
    "promo_bonus": "Promo bonus",
    "review_bonus": "Review bonus",
    "referral_bonus": "Referral bonus",
    "order_refund": "Order refund",
    "meal_plan_purchase": "Meal plan purchase",
    "meal_plan_refund": "Meal plan refund",
    "manual_grant": "Bonus from support",
    "withdrawal_reversal": "Withdrawal reversal",
    "direct_order_payment": "Card order payment",
}

_REFUND_LABELS = {
    "order_refund": "Order refund",
    "meal_plan_refund": "Meal plan refund",
}


def _friendly_label(tx: CoinTransaction) -> str:
    """Customer-readable label derived from kind + lot source kind."""
    kind = tx.kind

    if kind == CoinTransactionKind.GRANT:
        source = tx.lot.source_kind if tx.lot_id else ""
        return _GRANT_LABELS.get(source, "Coin credit")

    if kind == CoinTransactionKind.REFUND:
        source = tx.lot.source_kind if tx.lot_id else ""
        return _REFUND_LABELS.get(source, "Refund")

    if kind == CoinTransactionKind.SPEND:
        return "Order payment"

    if kind == CoinTransactionKind.WITHDRAWAL:
        return "Withdrawal to bank"

    if kind == CoinTransactionKind.EXPIRE:
        if tx.lot_id and tx.lot.kind == CoinKind.MEAL_PLAN:
            return "Meal plan ended"
        return "Bonus coins expired"

    if kind == CoinTransactionKind.ADJUST:
        return "Adjusted by support"

    return "Coin activity"


class WalletBalanceOut(Schema):
    cash_balance_kobo: int
    bonus_balance_kobo: int
    meal_plan_balance_kobo: int
    reserved_kobo: int
    available_kobo: int
    total_balance_kobo: int


class WalletLotOut(Schema):
    id: int
    kind: str
    source_kind: str
    granted_kobo: int
    remaining_kobo: int
    expires_at: str | None
    granted_at: str


class WalletLotListOut(Schema):
    items: list[WalletLotOut]
    total: int
    limit: int
    offset: int


class WalletTransactionOut(Schema):
    id: int
    kind: str
    delta_kobo: int
    wallet_balance_after_kobo: int
    label: str
    created_at: str


class WalletTransactionListOut(Schema):
    items: list[WalletTransactionOut]
    total: int
    limit: int
    offset: int


@me_router.get("/wallet", auth=_ANY_AUTH, response=WalletBalanceOut)
def get_my_wallet(request):
    """Current wallet balances. Single call — everything the UI needs."""
    wallet = get_or_create_wallet(request.auth)
    wallet.refresh_from_db()
    available = _compute_available_kobo(wallet)
    return WalletBalanceOut(
        cash_balance_kobo=wallet.cash_balance_kobo,
        bonus_balance_kobo=wallet.bonus_balance_kobo,
        meal_plan_balance_kobo=wallet.meal_plan_balance_kobo,
        reserved_kobo=wallet.reserved_kobo,
        available_kobo=available,
        total_balance_kobo=(
            wallet.cash_balance_kobo
            + wallet.bonus_balance_kobo
            + wallet.meal_plan_balance_kobo
        ),
    )


@me_router.get("/wallet/lots", auth=_ANY_AUTH, response=WalletLotListOut)
def list_my_wallet_lots(
    request,
    include_expired: bool = False,
    limit: int = 20,
    offset: int = 0,
):
    """Active coin lots with expiry dates.

    Defaults to active only (remaining > 0, not expired). Pass
    ``include_expired=true`` to see the full ledger of lots, including
    ones that have been fully spent or expired.
    """
    if limit < 1 or limit > 100:
        raise HttpError(400, "limit must be between 1 and 100")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")

    wallet = get_or_create_wallet(request.auth)
    qs = CoinLot.objects.filter(wallet=wallet).order_by("-granted_at", "-id")

    if not include_expired:
        now = timezone.now()
        qs = qs.filter(remaining_kobo__gt=0).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now)
        )

    total = qs.count()
    page = qs[offset : offset + limit]

    return WalletLotListOut(
        items=[
            WalletLotOut(
                id=lot.pk,
                kind=lot.kind,
                source_kind=lot.source_kind,
                granted_kobo=lot.granted_kobo,
                remaining_kobo=lot.remaining_kobo,
                expires_at=lot.expires_at.isoformat() if lot.expires_at else None,
                granted_at=lot.granted_at.isoformat(),
            )
            for lot in page
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@me_router.get(
    "/wallet/transactions",
    auth=_ANY_AUTH,
    response=WalletTransactionListOut,
)
def list_my_wallet_transactions(
    request,
    kind: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    """Transaction history with friendly labels.

    Never exposes: ``override_by``, ``notes``, ``created_by``,
    ``ref_type``, ``ref_id``. The customer only needs to know
    what changed, by how much, and when.
    """
    if limit < 1 or limit > 200:
        raise HttpError(400, "limit must be between 1 and 200")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")
    if kind is not None and kind not in CoinTransactionKind.values:
        raise HttpError(400, f"invalid kind '{kind}'")

    wallet = get_or_create_wallet(request.auth)
    qs = (
        CoinTransaction.objects
        .filter(wallet=wallet)
        .select_related("lot")
        .order_by("-created_at", "-id")
    )
    if kind is not None:
        qs = qs.filter(kind=kind)

    total = qs.count()
    page = qs[offset : offset + limit]

    return WalletTransactionListOut(
        items=[
            WalletTransactionOut(
                id=tx.pk,
                kind=tx.kind,
                delta_kobo=tx.delta_kobo,
                wallet_balance_after_kobo=tx.wallet_balance_after_kobo,
                label=_friendly_label(tx),
                created_at=tx.created_at.isoformat(),
            )
            for tx in page
        ],
        total=total,
        limit=limit,
        offset=offset,
    )