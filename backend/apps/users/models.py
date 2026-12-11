from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from .managers import UserManager

from apps.core.enums import AddressKind

PHONE_VALIDATOR = RegexValidator(
    r"^\+[1-9]\d{9,14}$",
    "Phone number must be in E.164 format, e.g. +2348012345678",
)


class Role(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    KITCHEN = "kitchen", "Kitchen"
    MANAGER = "manager", "Manager"
    OWNER = "owner", "Owner"


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(
        unique=True,
        blank=False,
        null=False,
        help_text="Primary identity. Verified at signup via email code.",
    )
    email_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set when the email code is confirmed. NULL = unverified.",
    )
    phone_number = models.CharField(
        max_length=20,
        unique=True,
        null=False,
        blank=False,
        validators=[PHONE_VALIDATOR],
        help_text=(
            "Required at signup. Unverified — dispatch contact only, "
            "not used for login."
        ),
    )
    handle = models.CharField(
        max_length=30, unique=True, null=True, blank=True
    )
    full_name = models.CharField(max_length=120, blank=True, default="")
    role = models.CharField(
        max_length=16, choices=Role.choices, default=Role.CUSTOMER, db_index=True
    )
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    token_version = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Incremented on sensitive changes (phone/email/password). "
            "JWTs carry the version at issue time; stale tokens are rejected."
        ),
    )
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["phone_number", "full_name"]

    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"

    def __str__(self) -> str:
        return self.email or self.phone_number or f"user#{self.pk}"

    def save(self, *args, **kwargs):
        # Normalize email for consistent uniqueness lookup.
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)


class OTPPurpose(models.TextChoices):
    # Legacy purposes kept so existing rows still resolve.
    LOGIN = "login", "Login (legacy)"
    VERIFY_PHONE = "verify_phone", "Verify phone (legacy)"
    PHONE_CHANGE_OLD = "phone_change_old", "Phone change — old phone (legacy)"
    PHONE_CHANGE_NEW = "phone_change_new", "Phone change — new phone (legacy)"
    # Active purposes.
    EMAIL_VERIFY = "email_verify", "Email verification"
    PASSWORD_RESET = "password_reset", "Password reset"
    PHONE_CHANGE = "phone_change", "Phone change"


class OTPCode(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="otp_codes",
        help_text="Set when the user is known before OTP creation.",
    )
    phone_number = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        validators=[PHONE_VALIDATOR],
        help_text="Set for SMS-based OTP (phone change). NULL for email codes.",
    )
    email = models.EmailField(
        null=True,
        blank=True,
        help_text="Set for email-based OTP (verify, reset). NULL for SMS codes.",
    )
    code_hash = models.CharField(max_length=128)
    purpose = models.CharField(
        max_length=24, choices=OTPPurpose.choices, default=OTPPurpose.LOGIN
    )
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["phone_number", "purpose", "created_at"],
                name="otp_phone_purpose_idx",
            ),
            models.Index(
                fields=["email", "purpose", "created_at"],
                name="otp_email_purpose_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(phone_number__isnull=False)
                    | models.Q(email__isnull=False)
                ),
                name="users_otpcode_has_identifier",
            ),
        ]

    def __str__(self) -> str:
        ident = self.phone_number or self.email or "?"
        return f"OTP {ident} ({self.purpose})"

    @property
    def is_expired(self) -> bool:
        return self.expires_at <= timezone.now()

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    def mark_consumed(self) -> None:
        self.consumed_at = timezone.now()
        self.save(update_fields=["consumed_at"])


class Address(models.Model):
    # Unchanged from current implementation — kept verbatim.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="addresses",
    )
    label = models.CharField(max_length=40)
    kind = models.CharField(max_length=16, choices=AddressKind.choices)
    zone = models.ForeignKey(
        "zones.Zone",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="addresses",
    )
    street = models.CharField(max_length=200, blank=True, default="")
    landmark = models.CharField(max_length=200, blank=True, default="")
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(kind="campus") | models.Q(zone_id__isnull=False),
                name="users_address_campus_requires_zone",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="campus") | ~models.Q(street=""),
                name="users_address_off_campus_requires_street",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default=True),
                name="users_address_one_default_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.label} ({self.get_kind_display()})"