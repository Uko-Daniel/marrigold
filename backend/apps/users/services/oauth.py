"""Google ID token verification.

Verifies ID tokens issued by Google during the front-end OAuth flow.
The front end (NextAuth / Google Sign-In JS) performs the full OAuth dance
and sends us the resulting ID token. We verify the token against Google's
public JWKS and extract the verified email.

No sessions, no redirect URLs, no django-allauth.

Requires ``settings.GOOGLE_OAUTH_CLIENT_ID``.
"""
from __future__ import annotations

from django.conf import settings
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from .exceptions import OAuthError


def verify_google_id_token(token: str) -> dict:
    """Verify a Google ID token. Return the payload (email, sub, name).

    Raises ``OAuthError`` for any verification failure:
    - missing/invalid token
    - expired token
    - audience mismatch (client_id doesn't match our app)
    - signature failure (Google JWKS reject)

    The returned dict is guaranteed to contain at least:
    - ``sub``: Google's stable user identifier
    - ``email``: verified email
    - ``email_verified``: True
    """
    if not token or not token.strip():
        raise OAuthError("missing ID token")

    client_id = getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "").strip()
    if not client_id:
        raise OAuthError(
            "GOOGLE_OAUTH_CLIENT_ID is not configured — OAuth is disabled"
        )

    try:
        payload = google_id_token.verify_oauth2_token(
            token,
            google_requests.Request(),
            audience=client_id,
        )
    except ValueError as exc:
        # google-auth raises ValueError for all verification failures:
        # expired, wrong audience, bad signature, malformed token.
        raise OAuthError(f"ID token rejected: {exc}") from exc

    if not payload.get("email_verified"):
        raise OAuthError(
            "Google account email is not verified — sign in with a "
            "verified Google account or use phone signup"
        )

    email = payload.get("email", "").strip().lower()
    if not email:
        raise OAuthError("ID token missing email claim")

    return {
        "sub": payload.get("sub", ""),
        "email": email,
        "email_verified": True,
        "full_name": payload.get("name", "") or "",
    }