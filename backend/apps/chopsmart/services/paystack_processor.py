"""Paystack PaymentProcessor implementation.

Reference implementation for hosts integrating Paystack. Requires
``settings.PAYSTACK_SECRET_KEY``. Hosts that use a different processor
implement ``PaymentProcessor`` themselves.

All fields marked ``# UNVERIFIED`` are assumptions about the Paystack API
that need confirmation against the sandbox before production use.

⚠️  ChopSmart does NOT handle or secure funds. This class calls the host's
own Paystack account with the host's own secret key. Settlement goes to
the host's bank account. The plugin is a ledger; the host provides the rail.
"""
from __future__ import annotations

import uuid

import httpx
from django.conf import settings

from .exceptions import WithdrawalProcessorError
from .payments import PaymentProcessor, TransferResult

_PAYSTACK_BASE_URL = "https://api.paystack.co"
_REQUEST_TIMEOUT_SECONDS = 30.0


class PaystackProcessor(PaymentProcessor):
    """Concrete PaymentProcessor backed by Paystack's Transfer API.

    Requires ``settings.PAYSTACK_SECRET_KEY`` to be set. If it isn't,
    constructing this class raises — that's intentional, so hosts
    discover misconfiguration at startup rather than at first withdrawal.
    """

    def __init__(self, secret_key: str | None = None) -> None:
        self.secret_key = (secret_key or getattr(settings, "PAYSTACK_SECRET_KEY", "")).strip()
        if not self.secret_key:
            raise WithdrawalProcessorError(
                "PAYSTACK_SECRET_KEY is not configured"
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/json",
        }

    def create_transfer(
        self, user, amount_kobo: int, bank_account: dict
    ) -> TransferResult:
        """Initiate a Paystack transfer.

        ``bank_account`` must include ``recipient_code`` — the Paystack
        recipient created earlier via ``POST /transferrecipient``. Recipient
        creation is a separate concern (Stage 6B: customer bank-account
        registration).
        """
        recipient_code = (bank_account or {}).get("recipient_code", "").strip()
        if not recipient_code:
            raise WithdrawalProcessorError(
                "bank_account missing 'recipient_code' — register the bank "
                "account first via POST /api/me/bank-accounts"
            )

        # UNVERIFIED: reference parameter. Paystack generates one by default;
        # providing our own makes webhook idempotency easier. Confirm accepted.
        payload = {
            "source": "balance",
            "amount": amount_kobo,
            "recipient": recipient_code,
            "reason": f"Withdrawal to {user.phone_number}",
            "reference": f"wd_{uuid.uuid4().hex[:24]}",
        }

        try:
            response = httpx.post(
                f"{_PAYSTACK_BASE_URL}/transfer",
                json=payload,
                headers=self._headers(),
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise WithdrawalProcessorError(
                f"Paystack request failed: {exc}"
            ) from exc

        if response.status_code != 200:
            raise WithdrawalProcessorError(
                f"Paystack returned {response.status_code}: "
                f"{response.text[:200]}"
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise WithdrawalProcessorError(
                f"Paystack returned non-JSON body: {response.text[:200]}"
            ) from exc

        if not body.get("status"):
            raise WithdrawalProcessorError(
                f"Paystack error: {body.get('message', 'unknown')}"
            )

        data = body.get("data", {})

        # UNVERIFIED: transfer_code vs reference. Paystack docs suggest
        # 'transfer_code' is the authoritative identifier for a transfer;
        # 'reference' is what we sent. Webhook payloads should be checked
        # against both.
        external_ref = (
            data.get("transfer_code")
            or data.get("reference")
            or ""
        )
        if not external_ref:
            raise WithdrawalProcessorError(
                "Paystack returned no transfer_code or reference"
            )

        # UNVERIFIED: transfer status. Paystack Transfers are async by default
        # (202 Accepted → OTP or automatic processing). Assume "pending" for
        # all real transfers; webhook resolves. If sandbox shows synchronous
        # success ("success"/"otp" etc.), adjust here.
        return TransferResult(external_ref=external_ref, status="pending")