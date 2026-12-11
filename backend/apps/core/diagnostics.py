"""Diagnostic read-only endpoints for Stage 3C/4A models.

These exist so models can be exercised via curl before the real kitchen
CRUD layer lands in Stage 5. Auth-gated, role-gated, read-only.

Not part of the sellable chopsmart plugin — imports from apps.users
on purpose (MarriGold integration glue).

NOTE: This module intentionally does NOT have `from __future__ import annotations`.
That flag combined with functools.wraps inside @require_roles breaks Ninja's
annotation resolution — Ninja looks up the wrapped function's string
annotations against the WRAPPER's __globals__, which lives in auth.py, not
here. Keeping annotations eager avoids the bug. Fixed systemically in Stage
4B when require_roles becomes a Ninja auth class.
"""
from ninja import Router, Schema

from apps.chopsmart.models import MenuItem, Promo, Rider
from apps.chopsmart.services.coins import get_or_create_wallet, grant_cash
from apps.users.auth import RoleBearer
from apps.users.models import User

diagnostics_router = Router(tags=["diagnostics"])

_KITCHEN_STAFF = RoleBearer("owner", "manager", "kitchen")
_MANAGER = RoleBearer("owner", "manager")
_OWNER = RoleBearer("owner")


# =========================================================================
# Stage 3C: read-only lists
# =========================================================================


class MenuItemOut(Schema):
    id: int
    name: str
    slug: str
    category: str
    base_price_kobo: int
    is_available: bool


class PromoOut(Schema):
    id: int
    code: str
    kind: str
    value: int
    is_active: bool


class RiderOut(Schema):
    id: int
    full_name: str
    phone_number: str
    kind: str
    vehicle: str
    is_active: bool


@diagnostics_router.get(
    "/menu-items", auth=_KITCHEN_STAFF, response=list[MenuItemOut]
)
def list_menu_items(request):
    return list(MenuItem.objects.filter(is_archived=False))


@diagnostics_router.get("/promos", auth=_MANAGER, response=list[PromoOut])
def list_promos(request):
    return list(Promo.objects.all())


@diagnostics_router.get("/riders", auth=_MANAGER, response=list[RiderOut])
def list_riders(request):
    return list(Rider.objects.all())


# =========================================================================
# Stage 4A: wallet diagnostics
# =========================================================================


class GrantCashIn(Schema):
    user_phone: str
    amount_kobo: int
    source_ref: str = ""


class WalletOut(Schema):
    user_phone: str
    cash_balance_kobo: int
    bonus_balance_kobo: int
    meal_plan_balance_kobo: int
    reserved_kobo: int
    total_balance_kobo: int
    available_kobo: int


class GrantResultOut(Schema):
    user_phone: str
    lot_id: int
    amount_kobo: int
    created: bool
    wallet: WalletOut


def _wallet_to_out(user, wallet):
    return WalletOut(
        user_phone=user.phone_number,
        cash_balance_kobo=wallet.cash_balance_kobo,
        bonus_balance_kobo=wallet.bonus_balance_kobo,
        meal_plan_balance_kobo=wallet.meal_plan_balance_kobo,
        reserved_kobo=wallet.reserved_kobo,
        total_balance_kobo=wallet.total_balance_kobo,
        available_kobo=wallet.available_kobo,
    )


@diagnostics_router.post(
    "/wallet/grant-cash", auth=_OWNER, response=GrantResultOut
)
def diag_grant_cash(request, payload: GrantCashIn):
    target = User.objects.get(phone_number=payload.user_phone)
    lot, created = grant_cash(
        target,
        payload.amount_kobo,
        source_ref=payload.source_ref,
        notes=f"diag grant by {request.auth.phone_number}",
        granted_by=request.auth,
    )
    wallet = get_or_create_wallet(target)
    wallet.refresh_from_db()
    return GrantResultOut(
        user_phone=target.phone_number,
        lot_id=lot.id,
        amount_kobo=lot.granted_kobo,
        created=created,
        wallet=_wallet_to_out(target, wallet),
    )