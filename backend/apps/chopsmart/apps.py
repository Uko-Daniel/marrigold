from django.apps import AppConfig


class ChopsmartConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.chopsmart"
    
    def ready(self) -> None:
        # Fail-fast on inconsistent pricing config before anything else runs.
        from apps.chopsmart.services.pricing import validate_config

        validate_config()

        # Register Paystack processor if PAYSTACK_SECRET_KEY is set.
        from django.conf import settings
        from apps.chopsmart.services import payments

        secret = getattr(settings, "PAYSTACK_SECRET_KEY", "").strip()
        if not secret:
            return

        from apps.chopsmart.services.paystack_processor import PaystackProcessor

        payments.register_processor(PaystackProcessor(secret_key=secret))

    def ready(self) -> None:
        """Register the Paystack processor if PAYSTACK_SECRET_KEY is set.

        Without a key, the StubPaymentProcessor remains registered (dev
        default). With a key, real Paystack calls happen for withdrawals.
        """
        from django.conf import settings
        from apps.chopsmart.services import payments

        secret = getattr(settings, "PAYSTACK_SECRET_KEY", "").strip()
        if not secret:
            return

        from apps.chopsmart.services.paystack_processor import PaystackProcessor

        payments.register_processor(PaystackProcessor(secret_key=secret))