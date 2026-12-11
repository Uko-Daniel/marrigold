"""Payment processor abstraction for ChopSmart.

ChopSmart is a ledger + reference implementation. It does not talk to any
specific payment processor. The host (e.g. MarriGold) registers a concrete
``PaymentProcessor`` at startup — Paystack, Flutterwave, Stripe, whatever.

In Stage 4C, only withdrawals use this interface. Top-ups are initiated by
the host's own code and land in the ledger via ``coins.grant_cash`` with a
``source_ref`` like ``paystack:txn_abc``. Webhook verification and idempotency
of grants live in the host's webhook handler (Stage 6 for MarriGold).

The stub processor always succeeds with a synthetic reference. Tests either
use the stub (happy path) or register a failing processor via
``register_processor`` (rollback path).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass
class TransferResult:
    external_ref: str
    status: str  # "succeeded" | "pending" | "failed"


class PaymentProcessor:
    """Interface the host implements. Both methods may raise."""

    def create_transfer(
        self, user, amount_kobo: int, bank_account: dict
    ) -> TransferResult:
        raise NotImplementedError


class StubPaymentProcessor(PaymentProcessor):
    """No-op processor for development and tests. Always succeeds."""

    def create_transfer(
        self, user, amount_kobo: int, bank_account: dict
    ) -> TransferResult:
        return TransferResult(
            external_ref=f"stub:{uuid.uuid4().hex}", status="succeeded"
        )


_processor: PaymentProcessor = StubPaymentProcessor()


def get_processor() -> PaymentProcessor:
    return _processor


def register_processor(processor: PaymentProcessor) -> None:
    """Host calls this at startup to install the real processor.

    ``register_processor(PaystackProcessor())`` in MarriGold's ``AppConfig.ready``.
    """
    global _processor
    _processor = processor