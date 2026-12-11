"""Exceptions for the Chowdeck client.

Callers catching ``ChowdeckError`` handle all client failures uniformly.
Subclasses signal specific failure modes for logging/metrics.
"""
from __future__ import annotations


class ChowdeckError(Exception):
    """Base for all Chowdeck client errors."""


class ChowdeckNotConfigured(ChowdeckError):
    """API key or merchant ref missing. Client construction failed."""


class ChowdeckAuthError(ChowdeckError):
    """401/403 from Chowdeck. Wrong API key, revoked, or scope missing."""


class ChowdeckNotFound(ChowdeckError):
    """404 from Chowdeck. Order reference unknown."""


class ChowdeckValidationError(ChowdeckError):
    """400 from Chowdeck, or client-side input validation failed."""


class ChowdeckServerError(ChowdeckError):
    """5xx from Chowdeck. Retry-able, but not without coordination."""


class ChowdeckSignatureError(ChowdeckError):
    """Webhook signature verification failed."""
    
class ChowdeckWebhookError(ChowdeckError):
    """Transient webhook-processing failure. Caller should return 5xx
    so Chowdeck retries."""