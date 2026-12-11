"""Tests for Sentry initialization logic."""
from __future__ import annotations

from unittest.mock import patch

import pytest


def test_sentry_no_dsn_is_noop(monkeypatch):
    """Empty SENTRY_DSN → sentry_sdk.init not called."""
    monkeypatch.setenv("SENTRY_DSN", "")

    from marrigold.settings import _configure_sentry

    with patch("sentry_sdk.init") as mock_init:
        result = _configure_sentry()

    assert result is None
    mock_init.assert_not_called()


def test_sentry_with_dsn_calls_init(monkeypatch):
    """With SENTRY_DSN set → sentry_sdk.init called with correct args."""
    monkeypatch.setenv("SENTRY_DSN", "https://test@sentry.io/123")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "test")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")

    from marrigold.settings import _configure_sentry

    with patch("sentry_sdk.init") as mock_init:
        result = _configure_sentry()

    assert result is not None
    mock_init.assert_called_once()
    kwargs = mock_init.call_args.kwargs
    assert kwargs["dsn"] == "https://test@sentry.io/123"
    assert kwargs["environment"] == "test"
    assert kwargs["traces_sample_rate"] == 0.1
    assert kwargs["send_default_pii"] is False
    assert len(kwargs["integrations"]) == 1  # DjangoIntegration


def test_sentry_defaults(monkeypatch):
    """SANE defaults: no traces, dev environment, no PII."""
    monkeypatch.setenv("SENTRY_DSN", "https://test@sentry.io/abc")
    monkeypatch.delenv("SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)

    from marrigold.settings import _configure_sentry

    with patch("sentry_sdk.init") as mock_init:
        _configure_sentry()

    kwargs = mock_init.call_args.kwargs
    assert kwargs["environment"] == "development"
    assert kwargs["traces_sample_rate"] == 0.0
    assert kwargs["send_default_pii"] is False