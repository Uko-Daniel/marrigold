"""Coin wallet service — the single writer for all coin state.

External modules import from here. Nothing else writes to CoinWallet,
CoinLot, CoinTransaction, or CoinReservation.

Design rules (Bible §3.6, invariant #4):
- ``CoinLot.remaining_kobo`` is the source of truth.
- ``CoinWallet.*_balance_kobo`` are caches, updated here transactionally.
- All mutations lock the wallet row with ``select_for_update`` before
  reading or writing, so concurrent calls cannot race the cache.

Idempotency:
- Every grant takes a ``source_ref``. If a lot with the same
  ``(wallet, source_ref)`` already exists, the grant is a no-op and
  returns the existing lot. Prevents double-credit on webhook replay.
- Empty ``source_ref`` means "no idempotency" — each call creates a
  new lot. Use for manual admin grants only.
  
  When ``cash_only=True``, the available check filters to cash lots only.
Used for meal-plan purchases, which must be paid from cash balance —
bonus and pre-existing meal_plan coins are never used for plan purchases.
"""
from __future__ import annotations

import logging
from datetime import datetime, time as dt_time, timedelta, timezone as dt_tz

from django.conf import settings
from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone

logger = logging.getLogger(__name__)

from apps.chopsmart.models import (
    CoinLot,
    CoinReservation,
    CoinTransaction,
    CoinWallet,
    Withdrawal,
)
from apps.core.enums import (
    CoinKind,
    CoinSourceKind,
    CoinTransactionKind,
    ReservationState,
    WithdrawalState,
)

from .exceptions import (
    CoinsError,
    InsufficientFunds,
    InvalidAmount,
    InvalidExpiry,
    ReservationError,
    VelocityLimitExceeded,
    WithdrawalError,
    WithdrawalProcessorError,
    WithdrawalReversalError,
)

# ---------------------------------------------------------------------------
# Wallet
# ---------------------------------------------------------------------------


def get_or_create_wallet(user) -> CoinWallet:
    """Return the user's wallet, creating it if needed. Idempotent."""
    wallet, _created = CoinWallet.objects.get_or_create(user=user)
    return wallet


def _lock_wallet(user) -> CoinWallet:
    """Inside an atomic block: fetch (or create) and lock the wallet row."""
    wallet, created = CoinWallet.objects.get_or_create(user=user)
    if not created:
        # Re-fetch with a row lock so no concurrent call can race our read.
        wallet = CoinWallet.objects.select_for_update().get(pk=wallet.pk)
    return wallet


# ---------------------------------------------------------------------------
# Internal: apply a grant to a locked wallet
# ---------------------------------------------------------------------------


_BALANCE_FIELD_BY_KIND = {
    CoinKind.CASH: "cash_balance_kobo",
    CoinKind.BONUS: "bonus_balance_kobo",
    CoinKind.MEAL_PLAN: "meal_plan_balance_kobo",
}


def _apply_grant(
    wallet: CoinWallet,
    *,
    kind: str,
    amount_kobo: int,
    source_kind: str,
    source_ref: str,
    expires_at: datetime | None,
    notes: str,
    granted_by,
) -> tuple[CoinLot, bool]:
    """Caller must hold the wallet row lock and be inside an atomic block."""
    if amount_kobo <= 0:
        raise InvalidAmount(f"amount_kobo must be positive, got {amount_kobo}")

    if expires_at is not None and expires_at <= timezone.now():
        raise InvalidExpiry("expires_at is in the past")

    # Idempotency: if source_ref is set and a lot exists, return it as-is.
    if source_ref:
        existing = CoinLot.objects.filter(
            wallet=wallet, source_ref=source_ref
        ).first()
        if existing is not None:
            return existing, False

    # Create the lot.
    lot = CoinLot.objects.create(
        wallet=wallet,
        kind=kind,
        source_kind=source_kind,
        source_ref=source_ref,
        granted_kobo=amount_kobo,
        remaining_kobo=amount_kobo,
        expires_at=expires_at,
        granted_by=granted_by,
        notes=notes,
    )

    # Update the wallet's cache field only.
    field = _BALANCE_FIELD_BY_KIND.get(kind)
    if field is None:
        raise CoinsError(f"Unknown coin kind: {kind!r}")
    setattr(wallet, field, getattr(wallet, field) + amount_kobo)
    wallet.save(update_fields=[field, "updated_at"])

    # Append the ledger row.
    CoinTransaction.objects.create(
        wallet=wallet,
        lot=lot,
        kind=CoinTransactionKind.GRANT,
        delta_kobo=amount_kobo,
        wallet_balance_after_kobo=wallet.total_balance_kobo,
        ref_type="grant",
        ref_id=source_ref,
        notes=notes,
        created_by=granted_by,
    )

    return lot, True


# ---------------------------------------------------------------------------
# Public: grants
# ---------------------------------------------------------------------------


def grant_cash(
    user,
    amount_kobo: int,
    *,
    source_ref: str = "",
    source_kind: str = CoinSourceKind.TOPUP,
    notes: str = "",
    granted_by=None,
) -> tuple[CoinLot, bool]:
    """Grant a cash lot. Never expires.

    Returns ``(lot, created)``. ``created`` is False on idempotent replay.
    """
    with transaction.atomic():
        wallet = _lock_wallet(user)
        return _apply_grant(
            wallet,
            kind=CoinKind.CASH,
            amount_kobo=amount_kobo,
            source_kind=source_kind,
            source_ref=source_ref,
            expires_at=None,
            notes=notes,
            granted_by=granted_by,
        )


def grant_bonus(
    user,
    amount_kobo: int,
    *,
    source_ref: str = "",
    source_kind: str = CoinSourceKind.PROMO_BONUS,
    expiry_days: int | None = None,
    notes: str = "",
    granted_by=None,
) -> tuple[CoinLot, bool]:
    """Grant a bonus lot. Expires in ``expiry_days`` (or the global default)."""
    days = expiry_days if expiry_days is not None else settings.BONUS_COIN_EXPIRY_DAYS
    if days <= 0:
        raise InvalidExpiry(f"expiry_days must be positive, got {days}")
    expires_at = timezone.now() + timedelta(days=days)

    with transaction.atomic():
        wallet = _lock_wallet(user)
        return _apply_grant(
            wallet,
            kind=CoinKind.BONUS,
            amount_kobo=amount_kobo,
            source_kind=source_kind,
            source_ref=source_ref,
            expires_at=expires_at,
            notes=notes,
            granted_by=granted_by,
        )


def grant_meal_plan(
    user,
    amount_kobo: int,
    *,
    plan_ref: str,
    expires_at: datetime,
    notes: str = "",
    granted_by=None,
) -> tuple[CoinLot, bool]:
    """Grant a meal-plan lot. Must have a future ``expires_at``."""
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=dt_tz.utc)

    with transaction.atomic():
        wallet = _lock_wallet(user)
        return _apply_grant(
            wallet,
            kind=CoinKind.MEAL_PLAN,
            amount_kobo=amount_kobo,
            source_kind=CoinSourceKind.MEAL_PLAN_PURCHASE,
            source_ref=plan_ref,
            expires_at=expires_at,
            notes=notes,
            granted_by=granted_by,
        )
        
# ---------------------------------------------------------------------------
# Reservation lifecycle: reserve → capture | void
# ---------------------------------------------------------------------------


def _compute_available_kobo(
    wallet: CoinWallet, *, cash_only: bool = False
) -> int:
    """Authoritative available balance: sum of unexpired lots minus reserved.

    Uses live `CoinLot` rows, not the wallet cache. The cache can be stale
    if an expiry job hasn't run yet; this function always reflects the truth.
    Caller MUST hold the wallet row lock before calling.

    When ``cash_only=True``, filters to ``kind=cash`` lots and still subtracts
    the full ``reserved_kobo``. This is conservative: existing reservations
    for bonus-inclusive orders may satisfy from bonus, but we count them
    against cash anyway. Better to slightly under-report available cash than
    to allow a cash-only reservation that later fails capture.
    """
    now = timezone.now()
    qs = CoinLot.objects.filter(wallet=wallet, remaining_kobo__gt=0).filter(
        models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now)
    )
    if cash_only:
        qs = qs.filter(kind=CoinKind.CASH)
    total = qs.aggregate(total=Sum("remaining_kobo"))["total"] or 0
    return total - wallet.reserved_kobo


def reserve(
    user,
    amount_kobo: int,
    *,
    ref: str,
    ttl_minutes: int = 30,
    cash_only: bool = False,
) -> CoinReservation:
    """Hold coins for a pending action.

    LEFO semantics deferred to capture — reservation only locks an *amount*.
    Which lots get drained is decided at capture time, when lot expiries are
    known to be fresh.

    Idempotency: same ``ref`` returns the existing ACTIVE reservation. A ref
    used by a non-ACTIVE reservation raises ``ReservationError`` — callers
    must generate a fresh ref for a retry after capture/void/expiry.
    """
    if amount_kobo <= 0:
        raise InvalidAmount(f"amount_kobo must be positive, got {amount_kobo}")
    if not ref:
        raise ReservationError("ref is required")

    with transaction.atomic():
        wallet = _lock_wallet(user)

        # Void any expired ACTIVE reservations for this wallet first.
        _void_expired_for_wallet(wallet)

        # Idempotency check.
        existing = CoinReservation.objects.filter(wallet=wallet, ref=ref).first()
        if existing is not None:
            if existing.state == ReservationState.ACTIVE:
                return existing
            raise ReservationError(
                f"reservation ref '{ref}' already exists in state '{existing.state}'"
            )

        available = _compute_available_kobo(wallet, cash_only=cash_only)
        if available < amount_kobo:
            label = "withdrawable cash" if cash_only else "available balance"
            raise InsufficientFunds(
                f"needed {amount_kobo} kobo from {label}, got {available} kobo"
            )

        reservation = CoinReservation.objects.create(
            wallet=wallet,
            amount_kobo=amount_kobo,
            state=ReservationState.ACTIVE,
            ref=ref,
            expires_at=timezone.now() + timedelta(minutes=ttl_minutes),
        )
        wallet.reserved_kobo += amount_kobo
        wallet.save(update_fields=["reserved_kobo", "updated_at"])
        return reservation


def capture(
    reservation: CoinReservation, *, cash_only: bool = False
) -> list[CoinTransaction]:
    """Drain lots (LEFO) to satisfy an ACTIVE reservation.

    On any failure, the transaction rolls back entirely — no partial spend.

    LEFO order: lots with earliest ``expires_at`` first; NULL (cash, never
    expires) last; tie-break by ``granted_at`` ascending. Expired lots are
    skipped — if they were the only source, capture raises InsufficientFunds.

    When ``cash_only=True``, only cash lots are drained. Used for meal-plan
    purchases which must be paid from cash balance.
    """
    with transaction.atomic():
        res = (
            CoinReservation.objects.select_for_update().get(pk=reservation.pk)
        )
        if res.state != ReservationState.ACTIVE:
            raise ReservationError(
                f"cannot capture reservation in state '{res.state}'"
            )
        
        if res.expires_at <= timezone.now():
            raise ReservationError(
                f"reservation #{res.pk} expired at "
                f"{res.expires_at.isoformat()}"
            )

        wallet = CoinWallet.objects.select_for_update().get(pk=res.wallet_id)
        now = timezone.now()

        lots_qs = (
            CoinLot.objects.select_for_update()
            .filter(wallet=wallet, remaining_kobo__gt=0)
            .filter(
                models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now)
            )
        )
        if cash_only:
            lots_qs = lots_qs.filter(kind=CoinKind.CASH)
        lots = lots_qs.order_by(
            models.F("expires_at").asc(nulls_last=True),
            "granted_at",
            "id",
        )

        remaining = res.amount_kobo
        transactions: list[CoinTransaction] = []

        for lot in lots:
            if remaining == 0:
                break
            take = min(remaining, lot.remaining_kobo)
            lot.remaining_kobo -= take
            lot.save(update_fields=["remaining_kobo"])

            field = _BALANCE_FIELD_BY_KIND[lot.kind]
            setattr(wallet, field, getattr(wallet, field) - take)

            tx = CoinTransaction.objects.create(
                wallet=wallet,
                lot=lot,
                kind=CoinTransactionKind.SPEND,
                delta_kobo=-take,
                wallet_balance_after_kobo=wallet.total_balance_kobo,
                ref_type="order",
                ref_id=res.ref,
                notes=f"capture reservation #{res.pk}",
            )
            transactions.append(tx)
            remaining -= take

        if remaining > 0:
            raise InsufficientFunds(
                f"reservation #{res.pk} required {res.amount_kobo} kobo, "
                f"only {res.amount_kobo - remaining} was available at capture"
            )

        wallet.reserved_kobo -= res.amount_kobo
        wallet.save(
            update_fields=[
                "cash_balance_kobo",
                "bonus_balance_kobo",
                "meal_plan_balance_kobo",
                "reserved_kobo",
                "updated_at",
            ]
        )

        res.state = ReservationState.CAPTURED
        res.resolved_at = now
        res.save(update_fields=["state", "resolved_at"])

        return transactions

def void(reservation: CoinReservation) -> None:
    """Release an ACTIVE reservation without spending."""
    with transaction.atomic():
        res = (
            CoinReservation.objects.select_for_update().get(pk=reservation.pk)
        )
        if res.state != ReservationState.ACTIVE:
            raise ReservationError(f"cannot void reservation in state '{res.state}'")

        wallet = CoinWallet.objects.select_for_update().get(pk=res.wallet_id)
        wallet.reserved_kobo -= res.amount_kobo
        wallet.save(update_fields=["reserved_kobo", "updated_at"])

        res.state = ReservationState.VOIDED
        res.resolved_at = timezone.now()
        res.save(update_fields=["state", "resolved_at"])


def run_expired_reservations(wallet: CoinWallet | None = None) -> int:
    """Void all ACTIVE reservations past ``expires_at``. Returns count voided.

    If ``wallet`` is given, only that wallet is swept. Callers holding the
    wallet lock should pass it so we don't re-lock.
    """
    qs = CoinReservation.objects.filter(
        state=ReservationState.ACTIVE,
        expires_at__lte=timezone.now(),
    )
    if wallet is not None:
        qs = qs.filter(wallet=wallet)

    count = 0
    for res in qs:
        try:
            void(res)
            count += 1
        except ReservationError:
            # Race with another worker; skip.
            continue
    return count


def _void_expired_for_wallet(wallet: CoinWallet) -> None:
    """Internal helper — void expired reservations for a single wallet.

    Assumes caller holds the wallet lock and is inside an atomic block.
    """
    now = timezone.now()
    expired = CoinReservation.objects.filter(
        wallet=wallet,
        state=ReservationState.ACTIVE,
        expires_at__lte=now,
    )
    for res in expired:
        # Call void without re-locking — we already hold the wallet lock.
        wallet.reserved_kobo -= res.amount_kobo
        res.state = ReservationState.VOIDED
        res.resolved_at = now
        res.save(update_fields=["state", "resolved_at"])
    if expired.exists():
        wallet.save(update_fields=["reserved_kobo", "updated_at"])
        
# ---------------------------------------------------------------------------
# Refunds (order refunds → new cash lot)
# ---------------------------------------------------------------------------


def refund(
    user,
    amount_kobo: int,
    *,
    source_ref: str,
    notes: str = "",
    granted_by=None,
) -> tuple[CoinLot, bool]:
    """Credit a refund as a new cash lot.

    Idempotent on ``source_ref``. Callers must pass a stable ref (e.g.
    ``order:{public_id}:refund``) so a retried refund never double-credits.
    """
    return grant_cash(
        user,
        amount_kobo,
        source_ref=source_ref,
        source_kind=CoinSourceKind.ORDER_REFUND,
        notes=notes,
        granted_by=granted_by,
    )


# ---------------------------------------------------------------------------
# Withdrawals (cash → host's payment processor)
# ---------------------------------------------------------------------------


def _compute_withdrawable_cash(wallet: CoinWallet) -> int:
    """Cash a customer can withdraw right now.

    Conservative: total unexpired cash lots minus reserved_kobo. This can
    under-report available cash when bonus/meal_plan coins would satisfy
    reservations at capture time (LEFO order). Documented edge case; the
    stricter rule is safer — better to make a customer contact support than
    to allow a withdrawal that leaves a reservation unfillable.
    """
    now = timezone.now()
    total_cash = (
        CoinLot.objects.filter(
            wallet=wallet, kind=CoinKind.CASH, remaining_kobo__gt=0
        )
        .filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))
        .aggregate(t=Sum("remaining_kobo"))["t"]
        or 0
    )
    return max(0, total_cash - wallet.reserved_kobo)


def _count_withdrawals_since(user, since) -> tuple[int, int]:
    """Return ``(count, total_kobo)`` of withdrawals since the datetime."""
    qs = CoinTransaction.objects.filter(
        wallet__user=user,
        kind=CoinTransactionKind.WITHDRAWAL,
        created_at__gte=since,
    )
    agg = qs.aggregate(count=models.Count("id"), total=Sum("delta_kobo"))
    return agg["count"] or 0, -(agg["total"] or 0)  # deltas are negative


def _debit_cash_lots(
    wallet: CoinWallet, amount_kobo: int, *, ref_id: str, notes: str = ""
) -> list[CoinTransaction]:
    """Drain cash lots FIFO by granted_at. Caller must hold wallet lock.

    Cash lots have ``expires_at=None`` so no expiry filter is needed.
    Raises ``CoinsError`` if the wallet doesn't have enough cash — but that
    should be impossible because the caller pre-checked ``available_cash``.
    """
    remaining = amount_kobo
    txs: list[CoinTransaction] = []
    lots = (
        CoinLot.objects.select_for_update()
        .filter(wallet=wallet, kind=CoinKind.CASH, remaining_kobo__gt=0)
        .order_by("granted_at", "id")
    )
    for lot in lots:
        if remaining == 0:
            break
        take = min(remaining, lot.remaining_kobo)
        lot.remaining_kobo -= take
        lot.save(update_fields=["remaining_kobo"])

        wallet.cash_balance_kobo -= take

        tx = CoinTransaction.objects.create(
            wallet=wallet,
            lot=lot,
            kind=CoinTransactionKind.WITHDRAWAL,
            delta_kobo=-take,
            wallet_balance_after_kobo=wallet.total_balance_kobo,
            ref_type="withdrawal",
            ref_id=ref_id,
            notes=notes,
        )
        txs.append(tx)
        remaining -= take

    if remaining > 0:
        raise CoinsError(
            f"withdrawal debit failed to drain — {remaining} kobo unaccounted"
        )
    return txs


def _withdrawal_transactions(withdrawal: Withdrawal) -> list[CoinTransaction]:
    """Fetch all WITHDRAWAL transactions for a Withdrawal row."""
    return list(
        CoinTransaction.objects.filter(
            wallet=withdrawal.wallet,
            kind=CoinTransactionKind.WITHDRAWAL,
            ref_type="withdrawal",
            ref_id=str(withdrawal.pk),
        ).order_by("id")
    )


def request_withdrawal(
    user,
    amount_kobo: int,
    *,
    bank_account: dict,
    ref: str,
    override_by=None,
) -> tuple[Withdrawal, list[CoinTransaction]]:
    """Two-phase cash withdrawal.

    Returns ``(withdrawal, coin_transactions)``. The withdrawal may be in
    state ``pending`` (in-flight, awaiting webhook), ``succeeded`` (sync
    processor), or ``failed`` (processor refused; coins already reversed).

    Idempotent on ``(wallet, ref)``. Same ref returns the existing
    withdrawal and its original transactions. Callers retrying after a
    ``failed`` state must supply a fresh ``ref``.

    Velocity limits are enforced unless ``override_by`` is a manager.
    """
    from . import payments  # local import — avoids circular at module load

    if amount_kobo < settings.WITHDRAWAL_MIN_KOBO:
        raise WithdrawalError(
            f"amount {amount_kobo} kobo is below minimum "
            f"{settings.WITHDRAWAL_MIN_KOBO}"
        )
    if not ref:
        raise WithdrawalError("ref is required")

    # Fast-path idempotency (outside atomic).
    existing = (
        Withdrawal.objects.filter(wallet__user=user, ref=ref)
        .select_related("wallet")
        .first()
    )
    if existing is not None:
        return existing, _withdrawal_transactions(existing)

    # Velocity checks (unless overridden by a manager).
    if not override_by:
        now = timezone.now()
        today_start = timezone.localtime(now).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        today_count, _ = _count_withdrawals_since(user, today_start)
        if today_count >= settings.WITHDRAWAL_MAX_PER_DAY:
            raise VelocityLimitExceeded(
                f"daily withdrawal limit ({settings.WITHDRAWAL_MAX_PER_DAY}) reached"
            )
        rolling_30d_start = now - timedelta(days=30)
        _, rolling_total = _count_withdrawals_since(user, rolling_30d_start)
        if rolling_total + amount_kobo > settings.WITHDRAWAL_CAP_30D_KOBO:
            raise VelocityLimitExceeded(
                f"30-day withdrawal cap ({settings.WITHDRAWAL_CAP_30D_KOBO} kobo) exceeded"
            )

    processor = payments.get_processor()
    processor_name = type(processor).__name__

    # --- Phase 1: debit + create pending Withdrawal ---
    with transaction.atomic():
        wallet = _lock_wallet(user)
        _void_expired_for_wallet(wallet)

        available_cash = _compute_withdrawable_cash(wallet)
        if available_cash < amount_kobo:
            raise InsufficientFunds(
                f"needed {amount_kobo} kobo withdrawable cash, "
                f"available {available_cash} kobo"
            )

        withdrawal = Withdrawal.objects.create(
            wallet=wallet,
            ref=ref,
            amount_kobo=amount_kobo,
            state=WithdrawalState.PENDING,
            bank_account=bank_account,
            processor=processor_name,
            requested_by=user,
            override_by=override_by,
        )

        note = ""
        if override_by:
            note = f"override by {override_by.phone_number}"
        txs = _debit_cash_lots(
            wallet, amount_kobo, ref_id=str(withdrawal.pk), notes=note
        )
        wallet.save(update_fields=["cash_balance_kobo", "updated_at"])

    # --- Phase 2: call the processor outside the atomic ---
    try:
        result = processor.create_transfer(user, amount_kobo, bank_account)
    except Exception as exc:
        # Processor rejected or errored — reverse via grant_cash.
        try:
            grant_cash(
                user,
                amount_kobo,
                source_ref=f"withdrawal_reversal:{withdrawal.pk}",
                source_kind=CoinSourceKind.WITHDRAWAL_REVERSAL,
                notes=f"reversal: withdrawal #{withdrawal.pk} failed",
            )
        except Exception as rev_exc:
            raise WithdrawalReversalError(
                f"processor failed ({exc}) AND reversal failed ({rev_exc})"
            ) from rev_exc

        withdrawal.state = WithdrawalState.FAILED
        withdrawal.failure_reason = str(exc)[:200]
        withdrawal.resolved_at = timezone.now()
        withdrawal.save(
            update_fields=["state", "failure_reason", "resolved_at"]
        )
        return withdrawal, txs

    withdrawal.external_ref = result.external_ref

    if result.status == "succeeded":
        withdrawal.state = WithdrawalState.SUCCEEDED
        withdrawal.resolved_at = timezone.now()
    elif result.status == "pending":
        # Stays pending; webhook resolves.
        pass
    else:
        # Processor returned "failed" without raising.
        try:
            grant_cash(
                user,
                amount_kobo,
                source_ref=f"withdrawal_reversal:{withdrawal.pk}",
                source_kind=CoinSourceKind.WITHDRAWAL_REVERSAL,
                notes=f"reversal: withdrawal #{withdrawal.pk} status={result.status}",
            )
        except Exception as rev_exc:
            raise WithdrawalReversalError(
                f"processor status {result.status} AND reversal failed ({rev_exc})"
            ) from rev_exc

        withdrawal.state = WithdrawalState.FAILED
        withdrawal.failure_reason = f"processor status {result.status}"
        withdrawal.resolved_at = timezone.now()

    withdrawal.save(
        update_fields=["external_ref", "state", "resolved_at", "failure_reason"]
    )
    return withdrawal, txs


# ---------------------------------------------------------------------------
# Scheduled jobs: expiry and reminders
# ---------------------------------------------------------------------------


def run_expiry_job() -> dict[str, int]:
    """Process expired lots.

    - bonus lots: expire to zero (``CoinTransaction(expire)``)
    - meal_plan lots: zero the meal_plan lot, grant an equivalent cash lot,
      write one ``expire`` + one ``refund`` transaction
    - cash: never expires

    Idempotent: expired-and-zeroed lots are skipped (remaining_kobo == 0).
    """
    now = timezone.now()
    stats = {"bonus_expired": 0, "meal_plan_refunded": 0}

    # --- Bonus: expire to zero ---
    bonus_ids = list(
        CoinLot.objects.filter(
            kind=CoinKind.BONUS, remaining_kobo__gt=0, expires_at__lte=now
        ).values_list("id", flat=True)
    )
    for lot_id in bonus_ids:
        with transaction.atomic():
            lot = CoinLot.objects.select_for_update().get(pk=lot_id)
            if lot.remaining_kobo == 0:
                continue
            wallet = CoinWallet.objects.select_for_update().get(pk=lot.wallet_id)
            amount = lot.remaining_kobo
            wallet.bonus_balance_kobo -= amount
            CoinTransaction.objects.create(
                wallet=wallet,
                lot=lot,
                kind=CoinTransactionKind.EXPIRE,
                delta_kobo=-amount,
                wallet_balance_after_kobo=wallet.total_balance_kobo,
                ref_type="expiry",
                ref_id=str(lot.pk),
                notes="bonus expired",
            )
            lot.remaining_kobo = 0
            lot.save(update_fields=["remaining_kobo"])
            wallet.save(update_fields=["bonus_balance_kobo", "updated_at"])
            stats["bonus_expired"] += 1

    # --- Meal plan: refund to cash ---
    mp_ids = list(
        CoinLot.objects.filter(
            kind=CoinKind.MEAL_PLAN, remaining_kobo__gt=0, expires_at__lte=now
        ).values_list("id", flat=True)
    )
    for lot_id in mp_ids:
        with transaction.atomic():
            lot = CoinLot.objects.select_for_update().get(pk=lot_id)
            if lot.remaining_kobo == 0:
                continue
            wallet = CoinWallet.objects.select_for_update().get(pk=lot.wallet_id)
            amount = lot.remaining_kobo

            wallet.meal_plan_balance_kobo -= amount
            CoinTransaction.objects.create(
                wallet=wallet,
                lot=lot,
                kind=CoinTransactionKind.EXPIRE,
                delta_kobo=-amount,
                wallet_balance_after_kobo=wallet.total_balance_kobo,
                ref_type="expiry",
                ref_id=str(lot.pk),
                notes="meal plan expired → refunding to cash",
            )
            lot.remaining_kobo = 0
            lot.save(update_fields=["remaining_kobo"])

            wallet.cash_balance_kobo += amount
            new_lot = CoinLot.objects.create(
                wallet=wallet,
                kind=CoinKind.CASH,
                source_kind=CoinSourceKind.MEAL_PLAN_REFUND,
                source_ref=f"meal_plan_refund:{lot.pk}",
                granted_kobo=amount,
                remaining_kobo=amount,
                expires_at=None,
                notes=f"auto-refund from expired meal plan lot #{lot.pk}",
            )
            CoinTransaction.objects.create(
                wallet=wallet,
                lot=new_lot,
                kind=CoinTransactionKind.REFUND,
                delta_kobo=amount,
                wallet_balance_after_kobo=wallet.total_balance_kobo,
                ref_type="expiry",
                ref_id=f"meal_plan_refund:{lot.pk}",
                notes="meal plan refund",
            )
            wallet.save(
                update_fields=["cash_balance_kobo", "meal_plan_balance_kobo", "updated_at"]
            )
            stats["meal_plan_refunded"] += 1

    return stats


def expire_meal_plan_lot(lot: CoinLot, *, reason: str = "") -> CoinLot:
    """Zero a meal_plan lot and refund its remaining balance as cash.

    Extracted so cancel_plan (early termination) and run_expiry_job
    (natural expiry) produce identical transaction shapes. Idempotent
    on already-zero lots.

    Returns the newly created cash lot, or the original lot if already zero.
    """
    with transaction.atomic():
        lot = CoinLot.objects.select_for_update().get(pk=lot.pk)
        if lot.kind != CoinKind.MEAL_PLAN:
            raise CoinsError(
                f"expire_meal_plan_lot called on non-meal_plan lot {lot.pk} "
                f"(kind={lot.kind})"
            )
        if lot.remaining_kobo == 0:
            return lot

        wallet = CoinWallet.objects.select_for_update().get(pk=lot.wallet_id)
        amount = lot.remaining_kobo
        note = reason or "meal plan expired"

        wallet.meal_plan_balance_kobo -= amount
        CoinTransaction.objects.create(
            wallet=wallet,
            lot=lot,
            kind=CoinTransactionKind.EXPIRE,
            delta_kobo=-amount,
            wallet_balance_after_kobo=wallet.total_balance_kobo,
            ref_type="expiry",
            ref_id=str(lot.pk),
            notes=note,
        )
        lot.remaining_kobo = 0
        lot.save(update_fields=["remaining_kobo"])

        wallet.cash_balance_kobo += amount
        new_lot = CoinLot.objects.create(
            wallet=wallet,
            kind=CoinKind.CASH,
            source_kind=CoinSourceKind.MEAL_PLAN_REFUND,
            source_ref=f"meal_plan_refund:{lot.pk}",
            granted_kobo=amount,
            remaining_kobo=amount,
            expires_at=None,
            notes=f"auto-refund from expired meal plan lot #{lot.pk}",
        )
        CoinTransaction.objects.create(
            wallet=wallet,
            lot=new_lot,
            kind=CoinTransactionKind.REFUND,
            delta_kobo=amount,
            wallet_balance_after_kobo=wallet.total_balance_kobo,
            ref_type="expiry",
            ref_id=f"meal_plan_refund:{lot.pk}",
            notes="meal plan refund",
        )
        wallet.save(
            update_fields=[
                "cash_balance_kobo", "meal_plan_balance_kobo", "updated_at",
            ]
        )
        return new_lot

_REMINDER_WINDOWS = [(1, "d1"), (3, "d3"), (14, "d14")]

_REMINDER_KIND = {
    "d1": "bonus_expiring_d1",
    "d3": "bonus_expiring_d3",
    "d14": "bonus_expiring_d14",
}


def run_reminder_job() -> list[CoinLot]:
    """Fire the most-urgent un-sent reminder for each expiring lot.

    Marks the window in ``CoinLot.notifications_sent`` (JSON) and fires a
    notification via ``notify_async``. Returns the lots flagged this run.

    Rule: if a lot is 2 days from expiry and no reminders have fired, this
    fires ``d3`` (not ``d14`` — firing "14 days left" when only 2 remain is
    worse than useless). Once ``d3`` has fired, ``d1`` fires later when the
    lot enters the 1-day window.

    Caller is expected to run this on a schedule (Stage 6G / Procrastinate).
    """
    from apps.notifications.services.notifications import notify_async

    now = timezone.now()
    fired: list[CoinLot] = []

    candidates = CoinLot.objects.filter(
        kind__in=[CoinKind.BONUS, CoinKind.MEAL_PLAN],
        remaining_kobo__gt=0,
        expires_at__isnull=False,
        expires_at__gt=now,
    )

    for lot in candidates:
        time_to_expiry = lot.expires_at - now
        for days, key in _REMINDER_WINDOWS:
            if (
                time_to_expiry <= timedelta(days=days)
                and key not in (lot.notifications_sent or {})
            ):
                notifications = dict(lot.notifications_sent or {})
                notifications[key] = now.isoformat()
                lot.notifications_sent = notifications
                lot.save(update_fields=["notifications_sent"])
                fired.append(lot)

                try:
                    notify_async(
                        lot.wallet.user,
                        _REMINDER_KIND[key],
                        context={"amount_kobo": lot.remaining_kobo},
                    )
                except Exception as exc:
                    logger.warning(
                        "Reminder notification failed for lot %s: %s",
                        lot.pk, exc,
                    )

                break

    return fired

# ---------------------------------------------------------------------------
# Direct order payment (grant + immediate spend)
# ---------------------------------------------------------------------------


def grant_and_spend_for_order(
    user,
    amount_kobo: int,
    *,
    source_ref: str,
    order_ref: str,
    notes: str = "",
) -> tuple[CoinLot, list[CoinTransaction]]:
    """Grant cash then immediately spend it, all from one lot.

    Used for direct processor payments (e.g. Paystack card checkout) where
    the customer paid for a specific order, not to top up their wallet.
    The grant + spend happen in one transaction so the wallet net effect
    is **zero** — the customer's existing balance is untouched.

    This is intentionally different from ``reserve`` + ``capture``: those
    use LEFO draining which would consume existing lots first. Here we
    target the just-granted lot exclusively.

    Idempotent on ``source_ref``: replays return the existing lot + its
    spend transaction.

    Returns ``(lot, [spend_transaction])``. ``lot.remaining_kobo`` is 0;
    the full amount is recorded as a SPEND against ``order_ref``.
    """
    if amount_kobo <= 0:
        raise InvalidAmount(f"amount_kobo must be positive, got {amount_kobo}")
    if not source_ref:
        raise CoinsError("source_ref is required")
    if not order_ref:
        raise CoinsError("order_ref is required")

    with transaction.atomic():
        wallet = _lock_wallet(user)

        existing = CoinLot.objects.filter(
            wallet=wallet, source_ref=source_ref
        ).first()
        if existing is not None:
            spend_txs = list(
                CoinTransaction.objects.filter(
                    wallet=wallet,
                    lot=existing,
                    kind=CoinTransactionKind.SPEND,
                ).order_by("id")
            )
            return existing, spend_txs

        lot = CoinLot.objects.create(
            wallet=wallet,
            kind=CoinKind.CASH,
            source_kind=CoinSourceKind.DIRECT_ORDER_PAYMENT,
            source_ref=source_ref,
            granted_kobo=amount_kobo,
            remaining_kobo=amount_kobo,
            expires_at=None,
            notes=notes,
        )

        # Cache: grant then spend, two saves, both under lock.
        wallet.cash_balance_kobo += amount_kobo
        wallet.save(update_fields=["cash_balance_kobo", "updated_at"])

        CoinTransaction.objects.create(
            wallet=wallet,
            lot=lot,
            kind=CoinTransactionKind.GRANT,
            delta_kobo=amount_kobo,
            wallet_balance_after_kobo=wallet.total_balance_kobo,
            ref_type="grant",
            ref_id=source_ref,
            notes=notes,
        )

        # Spend the entire lot immediately.
        lot.remaining_kobo = 0
        lot.save(update_fields=["remaining_kobo"])
        wallet.cash_balance_kobo -= amount_kobo
        wallet.save(update_fields=["cash_balance_kobo", "updated_at"])

        spend_tx = CoinTransaction.objects.create(
            wallet=wallet,
            lot=lot,
            kind=CoinTransactionKind.SPEND,
            delta_kobo=-amount_kobo,
            wallet_balance_after_kobo=wallet.total_balance_kobo,
            ref_type="order",
            ref_id=order_ref,
            notes=f"direct payment for order {order_ref}",
        )

        return lot, [spend_tx]