"""Central assembly of the MarriGold Ninja API.

Each app contributes a Router; we attach them here exactly once.
"""
from __future__ import annotations

import sys

from django.conf import settings

from apps.chopsmart.api.customer import menu_router
from apps.chopsmart.api.mealplans import meal_plans_router
from apps.chowdeck.api import chowdeck_webhook_router
from apps.core.api import api
from apps.core.diagnostics import diagnostics_router
from apps.notifications.api import notifications_router
from apps.orders.api.customer import orders_router
from apps.orders.api.kitchen import kitchen_router
from apps.orders.api.payments import payments_router
from apps.orders.api.webhooks import webhooks_router
from apps.users.api import auth_router
from apps.users.api_me import me_router
from apps.users.api_oauth import oauth_router
from apps.users.api_wallet_public import wallet_public_router
from apps.zones.api import zones_router

api.add_router("/auth", auth_router)
api.add_router("/auth/oauth", oauth_router)
api.add_router("/me", me_router)
api.add_router("/me", notifications_router)

# _diag routes — dev/test only. Never mounted in production
# (DEBUG=0 and not running under pytest). See D-A5 in the debt register:
# `_diag/wallet/grant-cash` mints coins and must not be internet-reachable.
if settings.DEBUG or "pytest" in sys.modules:
    api.add_router("/_diag", diagnostics_router)

api.add_router("/menu", menu_router)
api.add_router("/meal-plans", meal_plans_router)
api.add_router("/zones", zones_router)
api.add_router("/orders", orders_router)
api.add_router("/payments", payments_router)
api.add_router("/kitchen", kitchen_router)
api.add_router("/webhooks", webhooks_router)
api.add_router("/webhooks", chowdeck_webhook_router)
api.add_router("/wallet", wallet_public_router)

__all__ = ["api"]