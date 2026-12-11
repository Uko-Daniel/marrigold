from typing import Any

from django.contrib.auth.base_user import BaseUserManager
from django.utils import timezone


class UserManager(BaseUserManager):
    """Manager for an email-first custom user.

    - ``create_user(email, ...)`` — customer or staff. Password optional;
      unusable if omitted.
    - ``create_superuser(email, ...)`` — forces password + staff/super flags;
      email is auto-verified.
    - ``create_oauth_user(email, phone_number, ...)`` — Google-verified
      email + required phone; email is auto-verified.
    """

    use_in_migrations = True

    def _create_user(
        self,
        email: str,
        password: str | None,
        *,
        phone_number: str,
        full_name: str = "",
        **extra: Any,
    ):
        if not email:
            raise ValueError("email is required")
        if not phone_number:
            raise ValueError("phone_number is required")
        email = self.normalize_email(email).strip().lower()
        user = self.model(
            email=email,
            phone_number=phone_number.strip(),
            full_name=full_name,
            **extra,
        )
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_user(
        self,
        email: str,
        password: str | None = None,
        *,
        phone_number: str,
        full_name: str = "",
        **extra: Any,
    ):
        extra.setdefault("role", "customer")
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(
            email, password,
            phone_number=phone_number,
            full_name=full_name,
            **extra,
        )

    def create_superuser(
        self,
        email: str,
        password: str | None = None,
        *,
        phone_number: str,
        full_name: str = "",
        **extra: Any,
    ):
        extra.setdefault("role", "owner")
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        if not extra["is_staff"]:
            raise ValueError("Superuser must have is_staff=True.")
        if not extra["is_superuser"]:
            raise ValueError("Superuser must have is_superuser=True.")
        if not password:
            raise ValueError("Superuser must have a password.")
        extra["email_verified_at"] = timezone.now()
        return self._create_user(
            email, password,
            phone_number=phone_number,
            full_name=full_name,
            **extra,
        )

    def create_oauth_user(
        self,
        email: str,
        phone_number: str,
        *,
        full_name: str = "",
        password: str | None = None,
        **extra: Any,
    ):
        """Create a Google-OAuth user. Email verified by Google, phone required."""
        if not email or not email.strip():
            raise ValueError("email is required for OAuth users")
        if not phone_number or not phone_number.strip():
            raise ValueError("phone_number is required for OAuth users")
        extra.setdefault("role", "customer")
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        extra["email_verified_at"] = timezone.now()
        return self._create_user(
            email, password,
            phone_number=phone_number,
            full_name=full_name,
            **extra,
        )