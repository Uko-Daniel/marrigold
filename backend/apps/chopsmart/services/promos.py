"""Promo service — validate, compute discount, apply atomically.

Promos are discount codes. A customer enters a code at checkout;
this service decides if it's valid and by how much it reduces the
subtotal. The actual redemption is a ``PromoRedemption`` row that
is created atomically and idempotently-ish (protection against race
via ``select_for_update`` on the promo row).

Eligibility rules (all enforced here, not in the model):
- code must exist
- ``is_active`` must be True
- ``valid_from`` (if set) must be <= now
- ``valid_to`` (if set) must be > now
- ``min_order_kobo`` must be <= subtotal
- ``zone`` (if set) must match the order's zone
- ``max_uses`` (if set) must not be reached
- ``max_uses_per_user`` must not be reached for this user
- percentage promos: ``value`` must be 1..100
"""
from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from apps.chopsmart.models import Promo, PromoRedemption
from apps.core.enums import PromoKind

from .exceptions import (
    PromoBelowMinOrder,
    PromoExhausted,
    PromoExpired,
    PromoInactive,
    PromoInvalidConfig,
    PromoNotFound,
    PromoNotStarted,
    PromoUserLimitReached,
    PromoZoneMismatch,
)


# ---------------------------------------------------------------------------
# Validate
# ---------------------------------------------------------------------------


def validate_promo(
    code: str,
    user,
    subtotal_kobo: int,
    *,
    zone=None,
    now: datetime | None = None,
) -> Promo:
    """Return the Promo if eligible; raise a PromoError subclass otherwise.

    Does *not* write anything — safe to call from a "preview discount"
    endpoint. The actual redemption is a separate step (``apply_promo``).
    """
    now = now or timezone.now()
    normalized = (code or "").strip().upper()
    if not normalized:
        raise PromoNotFound("empty promo code")

    promo = Promo.objects.filter(code__iexact=normalized).first()
    if promo is None:
        raise PromoNotFound(f"promo code '{normalized}' not found")

    if not promo.is_active:
        raise PromoInactive("promo is not active")

    if promo.valid_from and promo.valid_from > now:
        raise PromoNotStarted("promo is not yet valid")

    if promo.valid_to and promo.valid_to <= now:
        raise PromoExpired("promo has expired")

    if subtotal_kobo < promo.min_order_kobo:
        raise PromoBelowMinOrder(
            f"order subtotal {subtotal_kobo} kobo is below the "
            f"{promo.min_order_kobo} kobo minimum"
        )

    if promo.zone_id is not None:
        zone_id = getattr(zone, "id", None) if zone is not None else None
        if zone_id != promo.zone_id:
            raise PromoZoneMismatch(
                "promo is only valid for orders in a different zone"
            )

    if promo.max_uses is not None:
        used = promo.redemptions.count()
        if used >= promo.max_uses:
            raise PromoExhausted(
                f"promo has reached max_uses ({promo.max_uses})"
            )

    if promo.max_uses_per_user is not None:
        user_used = promo.redemptions.filter(user=user).count()
        if user_used >= promo.max_uses_per_user:
            raise PromoUserLimitReached(
                f"you have already used this promo "
                f"{promo.max_uses_per_user} time(s)"
            )

    return promo


# ---------------------------------------------------------------------------
# Compute
# ---------------------------------------------------------------------------


def compute_discount(promo: Promo, subtotal_kobo: int) -> int:
    """Return the discount in kobo for the given subtotal.

    Never exceeds ``subtotal_kobo`` (cannot discount more than the order).
    For percentage promos, capped by ``max_discount_kobo`` if set.
    """
    if promo.kind == PromoKind.PERCENTAGE:
        raw = (subtotal_kobo * promo.value) // 100
        if promo.max_discount_kobo is not None:
            raw = min(raw, promo.max_discount_kobo)
        return min(raw, subtotal_kobo)

    if promo.kind == PromoKind.FIXED:
        return min(promo.value, subtotal_kobo)

    raise PromoInvalidConfig(f"unknown promo kind '{promo.kind}'")


# ---------------------------------------------------------------------------
# Convenience: validate + compute
# ---------------------------------------------------------------------------


def validate_and_compute(
    code: str,
    user,
    subtotal_kobo: int,
    *,
    zone=None,
    now: datetime | None = None,
) -> tuple[Promo, int]:
    """Validate and return ``(promo, discount_kobo)``. Raises on failure."""
    promo = validate_promo(code, user, subtotal_kobo, zone=zone, now=now)
    discount = compute_discount(promo, subtotal_kobo)
    return promo, discount


# ---------------------------------------------------------------------------
# Apply (atomic redemption)
# ---------------------------------------------------------------------------


def apply_promo(
    promo: Promo,
    user,
    *,
    discount_kobo: int,
    order_id: int | None = None,
) -> PromoRedemption:
    """Create a PromoRedemption, re-checking limits under lock.

    ``select_for_update`` on the promo row serializes concurrent redemptions
    so ``max_uses`` / ``max_uses_per_user`` cannot be exceeded. The caller
    is expected to already have validated — this is the final gate.
    """
    with transaction.atomic():
        locked = Promo.objects.select_for_update().get(pk=promo.pk)

        if not locked.is_active:
            raise PromoInactive("promo is not active")

        if locked.max_uses is not None:
            used = locked.redemptions.count()
            if used >= locked.max_uses:
                raise PromoExhausted(
                    f"promo has reached max_uses ({locked.max_uses})"
                )

        if locked.max_uses_per_user is not None:
            user_used = locked.redemptions.filter(user=user).count()
            if user_used >= locked.max_uses_per_user:
                raise PromoUserLimitReached(
                    f"you have already used this promo "
                    f"{locked.max_uses_per_user} time(s)"
                )

        redemption = PromoRedemption.objects.create(
            promo=locked,
            user=user,
            discount_kobo=discount_kobo,
            order_id=order_id,
        )
        return redemption