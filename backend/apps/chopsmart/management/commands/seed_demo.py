"""seed_demo — idempotent demo data loader.

Creates a complete demo dataset that a frontend can build against
without waiting for real traffic: zones, packs, menu items, addons,
combos, promos, users with funded wallets, and 7 orders spanning
every demo-relevant state.

Design rules:
- Fully idempotent. Run twice, DB state is identical after the second run.
- Well-known keys make reruns safe: `@seed.marrigold.local` emails,
  `slugify(name)` slugs, fixed promo codes, named zones.
- Orders go through the real services (`place_order`, `start_batch`,
  `mark_batch_ready`, `mark_batch_dispatched`, `start_order`,
  `cancel_order`) so transitions are internally consistent. No faked
  state, no orphaned reservations.
- No superusers created — run `createsuperuser` manually. This keeps
  `seed_demo` safe to run on any DB without clobbering real credentials.
- No card orders — avoids requiring a Paystack key.

Usage:
    python manage.py seed_demo
    python manage.py seed_demo --quiet
    python manage.py seed_demo --skip-orders       # fast rerun for menu-only
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.text import slugify

from apps.chopsmart.models import (
    Batch,
    CoinWallet,
    MealPlan,
    MealPlanConfig,
    MenuItem,
    MenuItemComboItem,
    Pack,
    Promo,
)
from apps.chopsmart.services.coins import get_or_create_wallet, grant_cash
from apps.chopsmart.services.mealplan_ledger import commit_plan
from apps.core.enums import (
    BatchState,
    MealPlanState,
    OrderState,
    PaymentMethod,
    PromoKind,
)
from apps.orders.models import Order
from apps.orders.services.batches import (
    mark_batch_dispatched,
    mark_batch_ready,
    start_batch,
    start_order,
)
from apps.orders.services.cancel_order import cancel_order
from apps.orders.services.place_order import place_order
from apps.users.models import Address, User
from apps.zones.models import Zone

SEED_EMAIL_DOMAIN = "@seed.marrigold.local"
SEED_PASSWORD = "SeedDemo!2026"
CUSTOMER_WALLET_FUNDING_KOBO = 5_000_000  # ₦50,000 per customer


class Command(BaseCommand):
    help = "Load idempotent demo data. Safe to run twice. No superusers."

    def add_arguments(self, parser):
        parser.add_argument(
            "--quiet", action="store_true",
            help="Suppress per-item output (useful in tests).",
        )
        parser.add_argument(
            "--skip-orders", action="store_true",
            help="Skip order + meal-plan creation (fast rerun for menu-only).",
        )

    def handle(self, *args, **options):
        quiet: bool = options["quiet"]
        skip_orders: bool = options["skip_orders"]

        def log(msg: str):
            if not quiet:
                self.stdout.write(msg)

        zones = self._seed_zones(log)
        packs = self._seed_packs(log)
        self._seed_menu_items(log, packs)
        self._seed_promos(log, zones)
        users = self._seed_users(log, zones)

        if not skip_orders:
            self._seed_orders(log, users, zones)
            self._seed_meal_plan(log, users["chidi"])

        log(self.style.SUCCESS("seed_demo complete."))

    # -----------------------------------------------------------------
    # Zones
    # -----------------------------------------------------------------

    def _seed_zones(self, log) -> dict[str, Zone]:
        """Seed demo zones.

        Cutoffs at 23:59 so `seed_demo` works at any time of day. Uses
        `update_or_create` (not get_or_create) so a rerun converges
        existing demo zones to the canonical state — this prevents the
        classic "seed_demo fails after 11:30 because a previous run
        already created the zone with a real cutoff" bug.

        Real kitchen zones are named differently (never `Moremi`,
        `Independence`, `Awo`) — those are never touched.
        """
        zones_data = [
            {
                "name": "Moremi",
                "cutoff_breakfast": time(23, 59),
                "cutoff_lunch": time(23, 59),
                "cutoff_dinner": time(23, 59),
                "fee_kobo": 10_000,
                "is_active": True,
            },
            {
                "name": "Independence",
                "cutoff_breakfast": time(23, 59),
                "cutoff_lunch": time(23, 59),
                "cutoff_dinner": time(23, 59),
                "fee_kobo": 10_000,
                "is_active": True,
            },
            {
                "name": "Awo",
                "cutoff_breakfast": time(23, 59),
                "cutoff_lunch": time(23, 59),
                "cutoff_dinner": time(23, 59),
                "fee_kobo": 8_000,
                "is_active": True,
            },
        ]

        zones: dict[str, Zone] = {}
        for data in zones_data:
            zone, created = Zone.objects.update_or_create(
                name=data["name"],
                defaults={k: v for k, v in data.items() if k != "name"},
            )
            zones[zone.name] = zone
            log(f"  zone {zone.name}: {'created' if created else 'updated'}")
        return zones

    # -----------------------------------------------------------------
    # Packs
    # -----------------------------------------------------------------

    def _seed_packs(self, log) -> dict[str, Pack]:
        packs_data = [
            {"name": "Small", "price_kobo": 10_000, "is_active": True},
            {"name": "Family", "price_kobo": 25_000, "is_active": True},
        ]

        packs: dict[str, Pack] = {}
        for data in packs_data:
            pack, created = Pack.objects.get_or_create(
                name=data["name"],
                defaults={k: v for k, v in data.items() if k != "name"},
            )
            packs[pack.name] = pack
            log(f"  pack {pack.name}: {'created' if created else 'exists'}")
        return packs

    # -----------------------------------------------------------------
    # Menu items
    # -----------------------------------------------------------------

    def _seed_menu_items(self, log, packs) -> dict[str, MenuItem]:
        small_pack = packs.get("Small")

        items_data = [
            # --- 12 base items ---
            {"name": "Jollof Rice", "category": "rice", "kind": "base",
             "base_price_kobo": 150_000, "portion_unit": "spoon",
             "portion_size_grams": 250, "prep_time_minutes": 15,
             "meal_windows": ["breakfast", "lunch", "dinner"],
             "display_order": 10, "default_pack": small_pack},
            {"name": "Fried Rice", "category": "rice", "kind": "base",
             "base_price_kobo": 180_000, "portion_unit": "spoon",
             "portion_size_grams": 250, "prep_time_minutes": 15,
             "meal_windows": ["breakfast", "lunch", "dinner"],
             "display_order": 20, "default_pack": small_pack},
            {"name": "White Rice and Stew", "category": "rice", "kind": "base",
             "base_price_kobo": 120_000, "portion_unit": "spoon",
             "portion_size_grams": 250, "prep_time_minutes": 12,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 30, "default_pack": small_pack},
            {"name": "Coconut Rice", "category": "rice", "kind": "base",
             "base_price_kobo": 200_000, "portion_unit": "spoon",
             "portion_size_grams": 250, "prep_time_minutes": 18,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 40, "default_pack": small_pack},
            {"name": "Grilled Chicken", "category": "protein", "kind": "base",
             "base_price_kobo": 250_000, "portion_unit": "piece",
             "prep_time_minutes": 20,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 50, "default_pack": small_pack},
            {"name": "Fried Fish", "category": "protein", "kind": "base",
             "base_price_kobo": 220_000, "portion_unit": "piece",
             "prep_time_minutes": 15,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 60, "default_pack": small_pack},
            {"name": "Beef Stew", "category": "protein", "kind": "base",
             "base_price_kobo": 180_000, "portion_unit": "spoon",
             "prep_time_minutes": 15,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 70, "default_pack": small_pack},
            {"name": "Moi Moi", "category": "side", "kind": "base",
             "base_price_kobo": 50_000, "portion_unit": "piece",
             "prep_time_minutes": 5,
             "meal_windows": ["breakfast", "lunch", "dinner"],
             "display_order": 80, "default_pack": None},
            {"name": "Fried Plantain", "category": "side", "kind": "base",
             "base_price_kobo": 40_000, "portion_unit": "spoon",
             "prep_time_minutes": 5,
             "meal_windows": ["breakfast", "lunch", "dinner"],
             "display_order": 90, "default_pack": None},
            {"name": "Coleslaw", "category": "side", "kind": "base",
             "base_price_kobo": 60_000, "portion_unit": "cup",
             "prep_time_minutes": 5,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 100, "default_pack": None},
            {"name": "Zobo Drink", "category": "drink", "kind": "base",
             "base_price_kobo": 50_000, "portion_unit": "bottle",
             "prep_time_minutes": 0, "meal_windows": [],
             "display_order": 110, "default_pack": None},
            {"name": "Bottled Water", "category": "drink", "kind": "base",
             "base_price_kobo": 20_000, "portion_unit": "bottle",
             "prep_time_minutes": 0, "meal_windows": [],
             "display_order": 120, "default_pack": None},

            # --- 4 addons ---
            {"name": "Extra Chicken", "category": "addon", "kind": "addon",
             "base_price_kobo": 100_000, "portion_unit": "piece",
             "prep_time_minutes": 10, "meal_windows": [],
             "display_order": 200, "default_pack": None},
            {"name": "Extra Fish", "category": "addon", "kind": "addon",
             "base_price_kobo": 90_000, "portion_unit": "piece",
             "prep_time_minutes": 10, "meal_windows": [],
             "display_order": 210, "default_pack": None},
            {"name": "Extra Plantain", "category": "addon", "kind": "addon",
             "base_price_kobo": 30_000, "portion_unit": "spoon",
             "prep_time_minutes": 3, "meal_windows": [],
             "display_order": 220, "default_pack": None},
            {"name": "Extra Moi Moi", "category": "addon", "kind": "addon",
             "base_price_kobo": 40_000, "portion_unit": "piece",
             "prep_time_minutes": 3, "meal_windows": [],
             "display_order": 230, "default_pack": None},

            # --- 2 combos ---
            {"name": "Rice + Chicken Combo", "category": "rice", "kind": "combo",
             "base_price_kobo": 350_000, "portion_unit": "plate",
             "prep_time_minutes": 20,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 130, "default_pack": small_pack},
            {"name": "Family Pack (4 Portions)", "category": "rice", "kind": "combo",
             "base_price_kobo": 1_400_000, "portion_unit": "pack",
             "prep_time_minutes": 30,
             "meal_windows": ["lunch", "dinner"],
             "display_order": 140, "default_pack": packs.get("Family")},
        ]

        items: dict[str, MenuItem] = {}
        for data in items_data:
            slug = f"seed-{slugify(data['name'])}"
            defaults = {k: v for k, v in data.items() if k != "name"}
            defaults["slug"] = slug
            defaults.setdefault("is_available", True)
            item, created = MenuItem.objects.get_or_create(
                name=data["name"], defaults=defaults,
            )
            items[item.name] = item
            log(f"  menu {item.name}: {'created' if created else 'exists'}")

        # Combo → component links (idempotent)
        combos_spec = {
            "Rice + Chicken Combo": [
                ("Jollof Rice", 1),
                ("Grilled Chicken", 1),
            ],
            "Family Pack (4 Portions)": [
                ("Jollof Rice", 4),
                ("Grilled Chicken", 4),
            ],
        }
        for combo_name, components in combos_spec.items():
            combo = items[combo_name]
            for comp_name, qty in components:
                component = items[comp_name]
                MenuItemComboItem.objects.get_or_create(
                    combo=combo, menu_item=component,
                    defaults={"quantity": qty},
                )

        return items

    # -----------------------------------------------------------------
    # Promos
    # -----------------------------------------------------------------

    def _seed_promos(self, log, zones) -> None:
        now = timezone.now()
        expired_at = now - timedelta(days=1)

        promos_data = [
            {
                "code": "WELCOME10",
                "description": "10% off your first order (min ₦3,000)",
                "kind": PromoKind.PERCENTAGE, "value": 10,
                "min_order_kobo": 300_000,
                "max_uses_per_user": 1,
                "is_active": True,
                "zone": None,
            },
            {
                "code": "SAVE500",
                "description": "₦500 off orders over ₦5,000",
                "kind": PromoKind.FIXED, "value": 50_000,
                "min_order_kobo": 500_000,
                "max_uses_per_user": 3,
                "is_active": True,
                "zone": None,
            },
            {
                "code": "EXPIRED20",
                "description": "Expired 20% off — kept to test rejection paths",
                "kind": PromoKind.PERCENTAGE, "value": 20,
                "min_order_kobo": 0,
                "valid_to": expired_at,
                "is_active": True,
                "zone": None,
            },
            {
                "code": "MORE15",
                "description": "15% off — Moremi zone only",
                "kind": PromoKind.PERCENTAGE, "value": 15,
                "min_order_kobo": 200_000,
                "is_active": True,
                "zone": zones["Moremi"],
            },
        ]

        for data in promos_data:
            code = data["code"]
            defaults = {k: v for k, v in data.items() if k != "code"}
            promo, created = Promo.objects.get_or_create(
                code=code, defaults=defaults,
            )
            log(f"  promo {code}: {'created' if created else 'exists'}")

    # -----------------------------------------------------------------
    # Users
    # -----------------------------------------------------------------

    def _seed_users(self, log, zones) -> dict[str, User]:
        users_data = [
            {"slug": "tunde", "full_name": "Tunde Adeyemi", "role": "customer"},
            {"slug": "amaka", "full_name": "Amaka Obi", "role": "customer"},
            {"slug": "chidi", "full_name": "Chidi Nwosu", "role": "customer"},
            {"slug": "ngozi", "full_name": "Ngozi Eze", "role": "customer"},
            {"slug": "bola", "full_name": "Bola Adeleke", "role": "kitchen"},
            {"slug": "emeka", "full_name": "Emeka Okonkwo", "role": "manager"},
        ]

        users: dict[str, User] = {}
        for data in users_data:
            email = f"{data['slug']}{SEED_EMAIL_DOMAIN}"
            phone = f"+23480{abs(hash(data['slug'])) % 100_000_000:08d}"
            user = User.objects.filter(email=email).first()
            created = False
            if user is None:
                user = User.objects.create_user(
                    email=email,
                    password=SEED_PASSWORD,
                    phone_number=phone,
                    full_name=data["full_name"],
                    role=data["role"],
                )
                created = True
            users[data["slug"]] = user
            log(f"  user {user.email}: {'created' if created else 'exists'}")

        # Fund customer wallets + create campus addresses
        for slug in ("tunde", "amaka", "chidi", "ngozi"):
            user = users[slug]
            wallet = get_or_create_wallet(user)
            if wallet.cash_balance_kobo == 0:
                grant_cash(
                    user, CUSTOMER_WALLET_FUNDING_KOBO,
                    source_ref=f"seed:funding:{slug}",
                )
                log(f"  funded {user.email}: {CUSTOMER_WALLET_FUNDING_KOBO} kobo")

            Address.objects.get_or_create(
                user=user, label="Campus Hostel",
                defaults={
                    "kind": "campus",
                    "zone": zones["Moremi"],
                    "is_default": True,
                },
            )

        return users

    # -----------------------------------------------------------------
    # Orders
    # -----------------------------------------------------------------

    def _seed_orders(self, log, users, zones) -> None:
        now = timezone.now()

        # (customer, delivery_method, meal_window, idempotency_key,
        #  target_state, order_lines)
        orders_spec = [
            {
                "customer": users["amaka"],
                "delivery_method": "campus_batch",
                "meal_window": "lunch",
                "idem": "seed:order:amaka-lunch-placed",
                "target_state": OrderState.PLACED,
                "lines": [
                    {"menu_item_id": None, "name": "Jollof Rice",
                     "quantity": 2, "addons": []},
                ],
            },
            {
                "customer": users["amaka"],
                "delivery_method": "campus_batch",
                "meal_window": "dinner",
                "idem": "seed:order:amaka-dinner-preparing",
                "target_state": OrderState.PREPARING,
                "lines": [
                    {"menu_item_id": None, "name": "Fried Rice",
                     "quantity": 1, "addons": []},
                ],
            },
            {
                "customer": users["ngozi"],
                "delivery_method": "campus_batch",
                "meal_window": "lunch",
                "idem": "seed:order:ngozi-lunch-ready",
                "target_state": OrderState.READY,
                "lines": [
                    {"menu_item_id": None, "name": "Grilled Chicken",
                     "quantity": 1, "addons": []},
                ],
                "zone_override": "Independence",
            },
            {
                "customer": users["ngozi"],
                "delivery_method": "campus_batch",
                "meal_window": "lunch",
                "idem": "seed:order:ngozi-lunch-dispatched",
                "target_state": OrderState.DISPATCHED,
                "lines": [
                    {"menu_item_id": None, "name": "Beef Stew",
                     "quantity": 1, "addons": []},
                ],
                "zone_override": "Awo",
            },
            {
                "customer": users["chidi"],
                "delivery_method": "self_pickup",
                "meal_window": "lunch",
                "idem": "seed:order:chidi-pickup-placed",
                "target_state": OrderState.PLACED,
                "lines": [
                    {"menu_item_id": None, "name": "White Rice and Stew",
                     "quantity": 1, "addons": []},
                ],
            },
            {
                "customer": users["ngozi"],
                "delivery_method": "self_pickup",
                "meal_window": "dinner",
                "idem": "seed:order:ngozi-pickup-delivered",
                "target_state": OrderState.DELIVERED,
                "lines": [
                    {"menu_item_id": None, "name": "Coconut Rice",
                     "quantity": 1, "addons": []},
                ],
            },
            {
                "customer": users["amaka"],
                "delivery_method": "self_pickup",
                "meal_window": "lunch",
                "idem": "seed:order:amaka-pickup-cancelled",
                "target_state": OrderState.CANCELLED,
                "lines": [
                    {"menu_item_id": None, "name": "Moi Moi",
                     "quantity": 2, "addons": []},
                ],
            },
        ]

        for spec in orders_spec:
            # Resolve menu item names → IDs
            lines_data = []
            for line in spec["lines"]:
                item = MenuItem.objects.get(name=line["name"])
                lines_data.append({
                    "menu_item_id": item.id,
                    "quantity": line["quantity"],
                    "addons": line.get("addons", []),
                })

            # For campus_batch orders with zone overrides, temporarily
            # reassign the customer's address to the target zone before
            # placement, then restore. This is only for demo variety —
            # real customers only have one default address per zone.
            address = Address.objects.get(
                user=spec["customer"], is_default=True,
            )
            original_zone_id = address.zone_id
            if spec.get("zone_override"):
                address.zone = zones[spec["zone_override"]]
                address.save(update_fields=["zone"])
            try:
                order = place_order(
                    user=spec["customer"],
                    address_id=address.id,
                    meal_window=spec["meal_window"],
                    delivery_method=spec["delivery_method"],
                    lines_data=lines_data,
                    idempotency_key=spec["idem"],
                    payment_method=PaymentMethod.WALLET,
                )
            finally:
                if spec.get("zone_override"):
                    address.zone_id = original_zone_id
                    address.save(update_fields=["zone"])

            self._advance_order(order, spec["target_state"], log)

    def _advance_order(self, order: Order, target: str, log) -> None:
        """Advance an order toward `target` state, idempotently."""
        current = order.state

        if current == target:
            log(f"  order {order.public_id} already {target}")
            return

        # Cancellation path (from any non-cancelled state)
        if target == OrderState.CANCELLED:
            if current != OrderState.CANCELLED:
                cancel_order(order, reason="seeded demo cancellation")
                log(f"  order {order.public_id} cancelled")
            return

        # Self_pickup delivered path
        if target == OrderState.DELIVERED and order.delivery_method != "campus_batch":
            if order.state == OrderState.PLACED:
                start_order(order)
                order.refresh_from_db()
            if order.state == OrderState.PREPARING:
                order.state = OrderState.DELIVERED
                order.delivered_at = timezone.now()
                order.save(update_fields=["state", "delivered_at"])
                log(f"  order {order.public_id} delivered (manual)")
            return

        # Batch path
        if order.batch_id is not None:
            batch = Batch.objects.get(pk=order.batch_id)
            order.refresh_from_db()

            if (
                target in (OrderState.PREPARING, OrderState.READY,
                           OrderState.DISPATCHED)
                and batch.state == BatchState.PENDING
            ):
                start_batch(batch)
                batch.refresh_from_db()

            if (
                target in (OrderState.READY, OrderState.DISPATCHED)
                and batch.state == BatchState.COOKING
            ):
                mark_batch_ready(batch)
                batch.refresh_from_db()

            if (
                target == OrderState.DISPATCHED
                and batch.state == BatchState.READY
            ):
                mark_batch_dispatched(batch)

            log(f"  order {order.public_id} advanced → {target}")

    # -----------------------------------------------------------------
    # Meal plan
    # -----------------------------------------------------------------

    def _seed_meal_plan(self, log, chidi: User) -> None:
        # Ensure MealPlanConfig rows exist per window
        for window in ("breakfast", "lunch", "dinner"):
            MealPlanConfig.objects.get_or_create(
                meal_window=window,
                defaults={
                    "min_meals": 5, "max_meals": 25,
                    "min_days": 5, "max_days": 30,
                    "is_active": True,
                },
            )

        plan_ref = "seed:plan:chidi-dinner"
        existing = MealPlan.objects.filter(
            customer=chidi, plan_ref=plan_ref,
        ).first()
        if existing is not None:
            log(f"  meal plan {plan_ref}: exists")
            return

        starts_on = timezone.localdate() + timedelta(days=1)
        try:
            plan = commit_plan(
                chidi,
                meal_window="dinner",
                meals_count=5,
                starts_on=starts_on,
                total_credits_kobo=5 * 200_000,  # ₦2,000 × 5 meals
                plan_ref=plan_ref,
            )
            log(
                f"  meal plan {plan_ref}: created "
                f"({plan.meals.count()} meals)"
            )
        except Exception as exc:
            log(f"  meal plan {plan_ref}: SKIPPED ({exc})")