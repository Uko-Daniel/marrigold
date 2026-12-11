"""Auth v2 — email-first identity, unverified phone, email-based OTP.

Pre-prod only. Reverse is lossy: placeholder emails and verified_at
timestamps cannot be reverted, so rollback preserves the migrated data.
"""
import django.core.validators
import django.utils.timezone
from django.db import migrations, models


def _backfill(apps, schema_editor):
    User = apps.get_model("users", "User")

    # Hard-fail if any user has a NULL phone — no silent fabrication.
    null_phone_ids = list(
        User.objects.filter(phone_number__isnull=True).values_list("id", flat=True)
    )
    if null_phone_ids:
        raise RuntimeError(
            "Cannot migrate to auth v2: users with NULL phone_number exist "
            f"(user ids: {null_phone_ids}). Assign phones manually, then rerun."
        )

    # Backfill blank emails with placeholders. Those users cannot log in
    # until a claim-account flow exists (out of scope for 6.10).
    for user in User.objects.filter(email="").only("id", "email"):
        user.email = f"user{user.pk}@placeholder.invalid"
        user.email_verified_at = None
        user.save(update_fields=["email", "email_verified_at"])

    # Trust staff/owner accounts — their emails came from setup, not signup.
    for user in User.objects.filter(
        is_staff=True, email_verified_at__isnull=True
    ).only("id", "date_joined"):
        user.email_verified_at = user.date_joined
        user.save(update_fields=["email_verified_at"])


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0005_otpcode_user_user_token_version_and_more"),
    ]

    operations = [
        # 1. New User field
        migrations.AddField(
            model_name="user",
            name="email_verified_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                help_text="Set when the email code is confirmed. NULL = unverified.",
            ),
        ),

        # 2. OTPCode: email field + phone nullable
        migrations.AddField(
            model_name="otpcode",
            name="email",
            field=models.EmailField(
                blank=True,
                null=True,
                help_text="Set for email-based OTP (verify, reset). NULL for SMS codes.",
            ),
        ),
        migrations.AlterField(
            model_name="otpcode",
            name="phone_number",
            field=models.CharField(
                blank=True,
                null=True,
                max_length=20,
                validators=[
                    django.core.validators.RegexValidator(
                        "^\\+[1-9]\\d{9,14}$",
                        "Phone number must be in E.164 format, e.g. +2348012345678",
                    )
                ],
                help_text="Set for SMS-based OTP (phone change). NULL for email codes.",
            ),
        ),

        # 3. OTPCode: at-least-one-identifier constraint + email index
        migrations.AddConstraint(
            model_name="otpcode",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(phone_number__isnull=False)
                    | models.Q(email__isnull=False)
                ),
                name="users_otpcode_has_identifier",
            ),
        ),
        migrations.AddIndex(
            model_name="otpcode",
            index=models.Index(
                fields=["email", "purpose", "created_at"],
                name="otp_email_purpose_idx",
            ),
        ),

        # 4. OTPPurpose choices (schema-neutral; keeps history honest)
        migrations.AlterField(
            model_name="otpcode",
            name="purpose",
            field=models.CharField(
                choices=[
                    ("login", "Login (legacy)"),
                    ("verify_phone", "Verify phone (legacy)"),
                    ("phone_change_old", "Phone change — old phone (legacy)"),
                    ("phone_change_new", "Phone change — new phone (legacy)"),
                    ("email_verify", "Email verification"),
                    ("password_reset", "Password reset"),
                    ("phone_change", "Phone change"),
                ],
                default="login",
                max_length=24,
            ),
        ),

        # 5. Backfill + hard-fail on NULL phone
        migrations.RunPython(_backfill, migrations.RunPython.noop),

        # 6. Tighten User.email: remove partial constraint, then unique=True
        migrations.RemoveConstraint(
            model_name="user",
            name="users_user_unique_email_non_empty",
        ),
        migrations.AlterField(
            model_name="user",
            name="email",
            field=models.EmailField(
                max_length=254,
                unique=True,
                help_text="Primary identity. Verified at signup via email code.",
            ),
        ),

        # 7. Tighten User.phone_number: non-null
        migrations.AlterField(
            model_name="user",
            name="phone_number",
            field=models.CharField(
                max_length=20,
                unique=True,
                validators=[
                    django.core.validators.RegexValidator(
                        "^\\+[1-9]\\d{9,14}$",
                        "Phone number must be in E.164 format, e.g. +2348012345678",
                    )
                ],
                help_text=(
                    "Required at signup. Unverified — dispatch contact only, "
                    "not used for login."
                ),
            ),
        ),
    ]