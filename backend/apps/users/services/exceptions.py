"""Exceptions for the OAuth service."""


class OAuthError(Exception):
    """Base for OAuth-flow errors."""


class OAuthProviderNotConfigured(OAuthError):
    """The requested provider has no client_id configured."""


class PhoneVerificationRequired(OAuthError):
    """OAuth succeeded but phone verification is still pending."""