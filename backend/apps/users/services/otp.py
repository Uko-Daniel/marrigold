"""OTP code generation, hashing, and verification.

Used by all auth flows: email verify, password reset, phone change.
Moved out of api.py so api_oauth.py has a stable import target
(previously imported private `_hash_code` from api.py — reverse dep).
"""
import secrets

from django.contrib.auth.hashers import check_password, make_password


def hash_code(code: str) -> str:
    return make_password(code)


def check_code(code: str, code_hash: str) -> bool:
    return check_password(code, code_hash)


def generate_code(length: int = 6) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))