"""Exceptions for the coins service.

Callers should catch ``CoinsError`` for any coin operation failure, or the
specific subclasses below for tailored handling.
"""
from __future__ import annotations


class CoinsError(Exception):
    """Base for all coin-service errors."""


class InvalidAmount(CoinsError):
    """Amount is zero, negative, or otherwise invalid."""


class InvalidExpiry(CoinsError):
    """Expiry timestamp is in the past."""


class InsufficientFunds(CoinsError):
    """Wallet doesn't have enough available balance.

    Raised by spend paths (Stage 4B+). Not used by grants.
    """


class ReservationError(CoinsError):
    """Generic error for reservation lifecycle violations (Stage 4B+)."""


class ReservationNotFound(ReservationError):
    """Reservation does not exist or is not in an actionable state (Stage 4B+)."""
    
class WithdrawalError(CoinsError):
    """Base for withdrawal-specific failures."""


class VelocityLimitExceeded(WithdrawalError):
    """A withdrawal velocity limit was hit."""


class WithdrawalProcessorError(WithdrawalError):
    """The underlying payment processor rejected the transfer."""
    
class PromoError(CoinsError):
    """Base for all promo-service errors.

    Subclasses distinguish *why* a promo is ineligible so the API can
    return a helpful message instead of a generic 400.
    """


class PromoNotFound(PromoError):
    """The code does not match any promo."""


class PromoInactive(PromoError):
    """The promo exists but ``is_active=False``."""


class PromoNotStarted(PromoError):
    """The promo's ``valid_from`` is in the future."""


class PromoExpired(PromoError):
    """The promo's ``valid_to`` has passed."""


class PromoBelowMinOrder(PromoError):
    """The order subtotal is below ``min_order_kobo``."""


class PromoZoneMismatch(PromoError):
    """The order's zone does not match the promo's zone scope."""


class PromoExhausted(PromoError):
    """The promo has reached ``max_uses`` total redemptions."""


class PromoUserLimitReached(PromoError):
    """This user has reached ``max_uses_per_user``."""


class PromoInvalidConfig(PromoError):
    """The promo's configuration is invalid (e.g. percentage > 100)."""
    
class MealPlanError(CoinsError):
    """Base for meal plan errors."""


class MealPlanConfigError(MealPlanError):
    """Plan parameters violate MealPlanConfig bounds (meals/days count)."""


class MealPlanCutoffPassed(MealPlanError):
    """The cutoff for choosing/swapping this meal has passed."""


class MealPlanStateError(MealPlanError):
    """Plan or PlanMeal is in the wrong state for the requested action."""


class MealPlanNotFound(MealPlanError):
    """No MealPlan matches the lookup (or not owned by caller)."""
    
class WithdrawalReversalError(WithdrawalError):
    """The reversal of a failed withdrawal could not be completed.

    This is rare — the reversal is a simple grant_cash. If it fails,
    the failed withdrawal's coins are still debited. Manual intervention
    required.
    """
    
class PaymentError(Exception):
    """Base for payment-flow errors."""


class PaymentNotFound(PaymentError):
    """Payment reference unknown."""


class PaymentOutOfBounds(PaymentError):
    """Requested amount is below/above the configured bounds."""


class PaymentInitError(PaymentError):
    """Processor refused or errored on transaction init."""


class WebhookError(Exception):
    """Base for webhook-processing errors."""


class WebhookSignatureError(WebhookError):
    """Signature did not match, or payload was malformed."""


class WebhookProcessingError(WebhookError):
    """Signature OK, but processing failed. Processor will retry."""