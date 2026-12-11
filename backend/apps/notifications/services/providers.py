"""NotificationProvider interface + stub implementation.

Hosts register a concrete provider at startup (see apps.py). Dev and
tests use ``StubProvider`` by default — it prints but never sends.

The interface is intentionally minimal. Each method either succeeds or
raises — no return values. Implementations own retry/backoff; the
caller only needs "did it work or not".
"""
from __future__ import annotations


class NotificationProvider:
    """Interface the host implements."""

    def send_sms(self, phone: str, message: str) -> None:
        raise NotImplementedError

    def send_email(
        self,
        to: str,
        subject: str,
        *,
        html: str,
        text: str,
        from_email: str | None = None,
    ) -> None:
        """Send an email.

        ``from_email`` is optional — providers that support per-call sender
        override should honour it. Others can ignore and use their default.
        """
        raise NotImplementedError

    def send_whatsapp(self, phone: str, message: str) -> None:
        """Optional. Default implementation is a no-op for portability."""
        return

class StubProvider(NotificationProvider):
    """Prints to stdout. Never fails. Default in dev + tests."""

    def send_sms(self, phone: str, message: str) -> None:
        print(f"[SMS STUB] to={phone} msg={message!r}")

    def send_email(
        self,
        to: str,
        subject: str,
        *,
        html: str,
        text: str,
        from_email: str | None = None,
    ) -> None:
        sender = from_email or "noreply@stub.local"
        print(f"[EMAIL STUB] from={sender} to={to} subj={subject!r}")

    def send_whatsapp(self, phone: str, message: str) -> None:
        print(f"[WA STUB] to={phone} msg={message!r}")

_provider: NotificationProvider = StubProvider()


def get_provider() -> NotificationProvider:
    return _provider


def register_provider(provider: NotificationProvider) -> None:
    """Host calls this at startup to install the real provider(s)."""
    global _provider
    _provider = provider