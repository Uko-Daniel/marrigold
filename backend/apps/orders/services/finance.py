"""Manager/owner finance dashboard queries.

Every figure computed from the ledger (CoinLot, CoinTransaction, Order).
No cached values — the ledger is the source of truth.
"""
from __future__ import annotations

from datetime import date as DateType
from datetime import datetime, time, timedelta

from django.db.models import Sum
from django.utils import timezone

from apps.chopsmart.models import (
    Batch,
    CoinLot,
    CoinTransaction,
    CoinWallet,
)
from apps.core.enums import (
    BatchState,
    CoinKind,
    CoinSourceKind,
    CoinTransactionKind,
    OrderState,
)
from apps.orders.models import Order

_BONUS_SOURCES = [
    CoinSourceKind.PROMO_BONUS,
    CoinSourceKind.REVIEW_BONUS,
    CoinSourceKind.REFERRAL_BONUS,
]

_PENDING_STATES = [
    OrderState.PLACED,
    OrderState.PREPARING,
    OrderState.READY,
    OrderState.DISPATCHED,
]

_ACTIVE_BATCH_STATES = [
    BatchState.PENDING,
    BatchState.COOKING,
    BatchState.READY,
    BatchState.DISPATCHED,
]


def _sum_or_zero(qs, field: str) -> int:
    result = qs.aggregate(t=Sum(field))["t"]
    return result or 0


def get_today_summary(now=None) -> dict:
    """Compute today's summary for the manager dashboard.

    All money fields are integer kobo. All timestamps use Lagos local day.
    """
    now = now or timezone.now()
    today_start = timezone.localtime(now).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    seven_days_out = now + timedelta(days=7)

    # --- Orders ---
    orders_placed_qs = Order.objects.filter(created_at__gte=today_start)
    orders_placed_count = orders_placed_qs.count()
    orders_placed_total = _sum_or_zero(orders_placed_qs, "total_kobo")

    orders_delivered_qs = Order.objects.filter(
        state=OrderState.DELIVERED, delivered_at__gte=today_start
    )
    orders_delivered_count = orders_delivered_qs.count()
    orders_delivered_total = _sum_or_zero(orders_delivered_qs, "total_kobo")

    # --- Cash flow today ---
    topups_today = _sum_or_zero(
        CoinLot.objects.filter(
            source_kind=CoinSourceKind.TOPUP, granted_at__gte=today_start
        ),
        "granted_kobo",
    )
    withdrawals_today_raw = _sum_or_zero(
        CoinTransaction.objects.filter(
            kind=CoinTransactionKind.WITHDRAWAL, created_at__gte=today_start
        ),
        "delta_kobo",
    )
    withdrawals_today = -withdrawals_today_raw  # deltas are negative
    bonus_granted_today = _sum_or_zero(
        CoinLot.objects.filter(
            source_kind__in=_BONUS_SOURCES, granted_at__gte=today_start
        ),
        "granted_kobo",
    )

    # --- Outstanding liability ---
    balances = CoinWallet.objects.aggregate(
        cash=Sum("cash_balance_kobo"),
        bonus=Sum("bonus_balance_kobo"),
        meal_plan=Sum("meal_plan_balance_kobo"),
        reserved=Sum("reserved_kobo"),
    )
    cash_outstanding = balances["cash"] or 0
    bonus_outstanding = balances["bonus"] or 0
    meal_plan_outstanding = balances["meal_plan"] or 0
    reserved = balances["reserved"] or 0
    total_outstanding = cash_outstanding + bonus_outstanding + meal_plan_outstanding

    # --- Expiring bonus ---
    bonus_expiring_7d = _sum_or_zero(
        CoinLot.objects.filter(
            kind=CoinKind.BONUS,
            remaining_kobo__gt=0,
            expires_at__gt=now,
            expires_at__lte=seven_days_out,
        ),
        "remaining_kobo",
    )

    # --- Operational ---
    active_batches_count = Batch.objects.filter(
        state__in=_ACTIVE_BATCH_STATES
    ).count()
    pending_orders_count = Order.objects.filter(
        state__in=_PENDING_STATES
    ).count()

    return {
        "orders_placed_today_count": orders_placed_count,
        "orders_placed_today_total_kobo": orders_placed_total,
        "orders_delivered_today_count": orders_delivered_count,
        "orders_delivered_today_total_kobo": orders_delivered_total,
        "topups_today_kobo": topups_today,
        "withdrawals_today_kobo": withdrawals_today,
        "bonus_granted_today_kobo": bonus_granted_today,
        "coins_cash_outstanding_kobo": cash_outstanding,
        "coins_bonus_outstanding_kobo": bonus_outstanding,
        "coins_meal_plan_outstanding_kobo": meal_plan_outstanding,
        "coins_reserved_kobo": reserved,
        "coins_total_outstanding_kobo": total_outstanding,
        "bonus_expiring_7d_kobo": bonus_expiring_7d,
        "active_batches_count": active_batches_count,
        "pending_orders_count": pending_orders_count,
    }
    
def get_ledger_page(
    *,
    from_date: DateType,
    to_date: DateType,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Owner-only raw ledger page.

    Dates are interpreted as Lagos-local. ``from_date`` inclusive,
    ``to_date`` inclusive. Timestamps in the response are ISO 8601 UTC.
    """
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(from_date, time.min), tz)
    end = timezone.make_aware(
        datetime.combine(to_date + timedelta(days=1), time.min), tz
    )

    qs = CoinTransaction.objects.filter(
        created_at__gte=start, created_at__lt=end
    )
    if kind is not None:
        qs = qs.filter(kind=kind)

    total = qs.count()
    rows = qs.order_by("-created_at")[offset : offset + limit]

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "id": tx.pk,
                "created_at": tx.created_at.isoformat(),
                "wallet_id": tx.wallet_id,
                "lot_id": tx.lot_id,
                "kind": tx.kind,
                "delta_kobo": tx.delta_kobo,
                "wallet_balance_after_kobo": tx.wallet_balance_after_kobo,
                "ref_type": tx.ref_type,
                "ref_id": tx.ref_id,
                "notes": tx.notes,
            }
            for tx in rows
        ],
    }