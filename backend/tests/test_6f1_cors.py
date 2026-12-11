"""Tests for CORS configuration.

Verifies:
- Requests from allowed origins get CORS headers.
- Requests from disallowed origins do not.
- Preflight OPTIONS works.
- Bearer Authorization header is allowed.
- ETag header is exposed.
"""
from __future__ import annotations

import pytest
from django.test import override_settings


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:3000"])
def test_allowed_origin_gets_cors_header(client):
    r = client.get(
        "/api/healthz",
        HTTP_ORIGIN="http://localhost:3000",
    )
    assert r.status_code == 200
    assert (
        r.headers.get("Access-Control-Allow-Origin")
        == "http://localhost:3000"
    )


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:3000"])
def test_disallowed_origin_gets_no_cors_header(client):
    r = client.get(
        "/api/healthz",
        HTTP_ORIGIN="http://evil.example.com",
    )
    assert r.status_code == 200
    # django-cors-headers omits the header entirely for non-allowed origins
    assert "Access-Control-Allow-Origin" not in r.headers


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:3000"])
def test_preflight_options_succeeds(client):
    """Browser sends OPTIONS before POST with custom headers."""
    r = client.options(
        "/api/orders",
        HTTP_ORIGIN="http://localhost:3000",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="Authorization, Content-Type",
    )
    # Django-cors-headers returns 200 with allow headers
    assert r.status_code == 200
    assert (
        r.headers.get("Access-Control-Allow-Origin")
        == "http://localhost:3000"
    )
    allow_methods = r.headers.get("Access-Control-Allow-Methods", "")
    assert "POST" in allow_methods
    allow_headers = r.headers.get("Access-Control-Allow-Headers", "").lower()
    assert "authorization" in allow_headers
    assert "content-type" in allow_headers


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:3000"])
def test_preflight_from_disallowed_origin_fails(client):
    r = client.options(
        "/api/orders",
        HTTP_ORIGIN="http://evil.example.com",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
    )
    assert "Access-Control-Allow-Origin" not in r.headers


@pytest.mark.django_db
@override_settings(
    CORS_ALLOWED_ORIGINS=["http://localhost:3000"],
    CORS_EXPOSE_HEADERS=["ETag"],
)
def test_etag_exposed_for_allowed_origin(client):
    """Front end needs to read ETag to do conditional requests."""
    from tests.factories import MenuItemFactory

    MenuItemFactory(name="Jollof")
    r = client.get(
        "/api/menu",
        HTTP_ORIGIN="http://localhost:3000",
    )
    assert r.status_code == 200
    # CORS_EXPOSE_HEADERS should be surfaced so front end can read ETag
    expose = r.headers.get("Access-Control-Expose-Headers", "")
    assert "ETag" in expose or "etag" in expose.lower()


@pytest.mark.django_db
@override_settings(CORS_ALLOWED_ORIGINS=["http://localhost:3000"])
def test_credentials_not_allowed(client):
    """We use bearer tokens, not cookies — CORS credentials must be off."""
    from django.conf import settings

    assert settings.CORS_ALLOW_CREDENTIALS is False

    r = client.get(
        "/api/healthz",
        HTTP_ORIGIN="http://localhost:3000",
    )
    # Even if the client asks for credentials, server must not grant them
    assert (
        r.headers.get("Access-Control-Allow-Credentials") != "true"
    )