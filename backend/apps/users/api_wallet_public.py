"""Public wallet endpoints — T&Cs values sourced from env config.

Unauthenticated. The frontend renders the T&Cs screen with whatever
this returns, so the numbers in the legal text can never drift from
the enforcement values in settings.py.
"""
from ninja import Router, Schema
from django.conf import settings

wallet_public_router = Router(tags=["wallet"])


class WalletTermsOut(Schema):
    bonus_expiry_days: int
    withdrawal_min_kobo: int
    withdrawal_max_per_day: int
    withdrawal_cap_30d_kobo: int
    topup_min_kobo: int
    topup_fee_kobo: int
    card_cancelled_policy: str


@wallet_public_router.get("/terms", response=WalletTermsOut)
def get_wallet_terms(request):
    """Return wallet terms values from env — single source of truth.

    The frontend renders these into the T&Cs page. Do not hardcode
    numbers in frontend copy.
    """
    return WalletTermsOut(
        bonus_expiry_days=settings.BONUS_COIN_EXPIRY_DAYS,
        withdrawal_min_kobo=settings.WITHDRAWAL_MIN_KOBO,
        withdrawal_max_per_day=settings.WITHDRAWAL_MAX_PER_DAY,
        withdrawal_cap_30d_kobo=settings.WITHDRAWAL_CAP_30D_KOBO,
        topup_min_kobo=settings.MIN_TOPUP_KOBO,
        topup_fee_kobo=settings.TOPUP_PROCESSING_FEE_KOBO,
        card_cancelled_policy=(
            "Cancelled card orders are credited to your wallet as cash "
            "coins, which can be spent on future orders or withdrawn to "
            "your bank account."
        ),
    )