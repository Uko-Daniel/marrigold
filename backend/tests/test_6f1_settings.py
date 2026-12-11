"""Tests for settings-level safety checks."""
from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured

from marrigold.settings import _validate_jwt_secret


def test_jwt_secret_prod_rejects_short():
    with pytest.raises(ImproperlyConfigured, match="at least 32 bytes"):
        _validate_jwt_secret("short-secret", debug=False)


def test_jwt_secret_prod_accepts_exactly_32():
    # 32 chars passes
    _validate_jwt_secret("x" * 32, debug=False)


def test_jwt_secret_prod_accepts_longer():
    _validate_jwt_secret(
        "a-very-long-secret-that-exceeds-thirty-two-bytes-easily",
        debug=False,
    )


def test_jwt_secret_dev_accepts_short():
    """In dev, weak secrets are allowed — silent, no warning at every test run."""
    _validate_jwt_secret("short", debug=True)
    _validate_jwt_secret("", debug=True)


def test_jwt_secret_error_message_is_actionable():
    """Error message must tell the operator how to fix it."""
    with pytest.raises(ImproperlyConfigured) as excinfo:
        _validate_jwt_secret("short", debug=False)
    msg = str(excinfo.value)
    assert "32 bytes" in msg
    assert "secrets.token_urlsafe" in msg