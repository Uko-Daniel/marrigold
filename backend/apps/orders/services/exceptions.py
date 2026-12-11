"""Exceptions for the order placement service.

All inheriting from ``OrderError`` so the API can catch one base type
and return a helpful message.
"""
from __future__ import annotations


class OrderError(Exception):
    """Base for all order-placement errors."""


class InvalidAddress(OrderError):
    """Address not found or not owned by the requesting user."""


class DeliveryUnavailable(OrderError):
    """Delivery method can't serve this order (zone inactive, no rider, etc.)."""


class CutoffPassed(OrderError):
    """The cutoff time for this meal window has passed."""


class ItemUnavailable(OrderError):
    """A menu item is unavailable for this meal_window / day."""


class UnsupportedDeliveryMethod(OrderError):
    """Delivery method not yet supported (relay, chowdeck)."""


class UnsupportedPaymentMethod(OrderError):
    """Payment method not yet supported (direct_paystack, hybrid)."""


class EmptyOrder(OrderError):
    """Order has no lines."""
    
class CannotCancel(OrderError):
    """Order is not in a cancellable state."""


class BatchStateError(OrderError):
    """Batch is not in a valid state for the requested transition."""


class BatchEmpty(OrderError):
    """Batch has no orders to act on."""