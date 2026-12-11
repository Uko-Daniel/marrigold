"""Customer meal plan endpoints.

Auth required (RoleBearer("customer")). Plans are user-scoped; every
lookup filters by `customer=request.auth` so cross-tenant access is
impossible by construction.

Paths:
- POST   /api/meal-plans
- GET    /api/meal-plans
- GET    /api/meal-plans/{public_id}
- POST   /api/meal-plans/{public_id}/meals/{date}/choose
- POST   /api/meal-plans/{public_id}/meals/{date}/swap
- POST   /api/meal-plans/{public_id}/cancel
"""
from datetime import date as DateType, timedelta
from uuid import UUID

from django.db.models import Count, Q
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.chopsmart.models import MealPlan, PlanMeal
from apps.chopsmart.services.exceptions import (
    CoinsError,
    InsufficientFunds,
    MealPlanConfigError,
    MealPlanCutoffPassed,
    MealPlanError,
    MealPlanNotFound,
    MealPlanStateError,
)
from apps.chopsmart.services.mealplan_ledger import (
    cancel_plan,
    choose_meal,
    commit_plan,
    swap_meal,
)
from apps.core.enums import MealPlanState, MealWindow, PlanMealState
from apps.users.auth import RoleBearer


meal_plans_router = Router(tags=["meal-plans"])

_CUSTOMER = RoleBearer("customer")


# --- Schemas ---


class CommitPlanIn(Schema):
    plan_ref: str
    meal_window: str
    meals_count: int
    starts_on: DateType
    total_credits_kobo: int


class PlanMealOut(Schema):
    date: DateType
    meal_window: str
    committed_amount_kobo: int
    state: str
    chosen_menu_item_id: int | None
    chosen_menu_item_name: str | None
    chosen_at: str | None
    fulfilled_at: str | None


class MealPlanSummaryOut(Schema):
    public_id: str
    plan_ref: str
    meal_window: str
    state: str
    total_credits_kobo: int
    credits_remaining_kobo: int
    starts_on: DateType
    ends_on: DateType
    meal_count: int
    chosen_count: int
    fulfilled_count: int
    created_at: str
    cancelled_at: str | None
    completed_at: str | None


class MealPlanDetailOut(MealPlanSummaryOut):
    meals: list[PlanMealOut]


class MealPlanListOut(Schema):
    items: list[MealPlanSummaryOut]
    total: int


class ChooseMealIn(Schema):
    menu_item_id: int


class SwapMealIn(Schema):
    menu_item_id: int


class CancelPlanIn(Schema):
    reason: str = ""


# --- Helpers ---


def _load_plan(user, public_id: str) -> MealPlan:
    try:
        uuid_val = UUID(public_id)
    except (ValueError, TypeError):
        raise HttpError(404, "meal plan not found") from None
    plan = (
        MealPlan.objects
        .filter(customer=user, public_id=uuid_val)
        .select_related("customer")
        .first()
    )
    if plan is None:
        raise HttpError(404, "meal plan not found")
    return plan


def _plan_meal_out(pm: PlanMeal) -> PlanMealOut:
    item = pm.chosen_menu_item
    return PlanMealOut(
        date=pm.date,
        meal_window=pm.meal_window,
        committed_amount_kobo=pm.committed_amount_kobo,
        state=pm.state,
        chosen_menu_item_id=pm.chosen_menu_item_id,
        chosen_menu_item_name=item.name if item else None,
        chosen_at=pm.chosen_at.isoformat() if pm.chosen_at else None,
        fulfilled_at=pm.fulfilled_at.isoformat() if pm.fulfilled_at else None,
    )


def _plan_summary(plan: MealPlan) -> MealPlanSummaryOut:
    stats = plan.meals.aggregate(
        total=Count("id"),
        chosen=Count("id", filter=Q(state=PlanMealState.CHOSEN)),
        fulfilled=Count("id", filter=Q(state=PlanMealState.FULFILLED)),
    )
    return MealPlanSummaryOut(
        public_id=str(plan.public_id),
        plan_ref=plan.plan_ref,
        meal_window=plan.meal_window,
        state=plan.state,
        total_credits_kobo=plan.total_credits_kobo,
        credits_remaining_kobo=plan.credits_remaining_kobo,
        starts_on=plan.starts_on,
        ends_on=plan.ends_on,
        meal_count=stats["total"] or 0,
        chosen_count=stats["chosen"] or 0,
        fulfilled_count=stats["fulfilled"] or 0,
        created_at=plan.created_at.isoformat(),
        cancelled_at=plan.cancelled_at.isoformat() if plan.cancelled_at else None,
        completed_at=plan.completed_at.isoformat() if plan.completed_at else None,
    )


def _handle_service_error(exc: Exception) -> None:
    """Map service exceptions to HttpError. Caller re-raises."""
    if isinstance(exc, InsufficientFunds):
        raise HttpError(402, str(exc)) from exc
    if isinstance(exc, MealPlanCutoffPassed):
        raise HttpError(409, str(exc)) from exc
    if isinstance(exc, MealPlanStateError):
        raise HttpError(409, str(exc)) from exc
    if isinstance(exc, MealPlanConfigError):
        raise HttpError(400, str(exc)) from exc
    if isinstance(exc, MealPlanError):
        raise HttpError(400, str(exc)) from exc
    if isinstance(exc, CoinsError):
        raise HttpError(400, str(exc)) from exc
    raise exc


# --- Endpoints ---


@meal_plans_router.post("", auth=_CUSTOMER, response={201: MealPlanSummaryOut})
def create_meal_plan(request, payload: CommitPlanIn):
    """Commit a meal plan. Coins are debited immediately (cash-only)."""
    user = request.auth
    today = timezone.localdate()

    if payload.starts_on <= today:
        raise HttpError(400, "starts_on must be a future date (at least tomorrow)")
    if payload.meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{payload.meal_window}'")

    try:
        plan = commit_plan(
            user,
            meal_window=payload.meal_window,
            meals_count=payload.meals_count,
            starts_on=payload.starts_on,
            total_credits_kobo=payload.total_credits_kobo,
            plan_ref=payload.plan_ref,
        )
    except Exception as exc:
        _handle_service_error(exc)

    # Reload with meals for counts.
    plan = MealPlan.objects.prefetch_related("meals").get(pk=plan.pk)
    return 201, _plan_summary(plan)


@meal_plans_router.get("", auth=_CUSTOMER, response=MealPlanListOut)
def list_meal_plans(
    request,
    state: str | None = None,
    meal_window: str | None = None,
):
    """List the current customer's meal plans, newest first."""
    if state is not None and state not in MealPlanState.values:
        raise HttpError(400, f"invalid state '{state}'")
    if meal_window is not None and meal_window not in MealWindow.values:
        raise HttpError(400, f"invalid meal_window '{meal_window}'")

    qs = (
        MealPlan.objects
        .filter(customer=request.auth)
        .prefetch_related("meals")
        .order_by("-created_at")
    )
    if state is not None:
        qs = qs.filter(state=state)
    if meal_window is not None:
        qs = qs.filter(meal_window=meal_window)

    items = [_plan_summary(p) for p in qs]
    return MealPlanListOut(items=items, total=len(items))


@meal_plans_router.get("/{public_id}", auth=_CUSTOMER, response=MealPlanDetailOut)
def get_meal_plan(request, public_id: str):
    """Detail view with all PlanMeal rows."""
    plan = _load_plan(request.auth, public_id)
    meals = (
        plan.meals
        .select_related("chosen_menu_item")
        .order_by("date")
    )
    summary = _plan_summary(plan)
    return MealPlanDetailOut(
        **summary.model_dump(),
        meals=[_plan_meal_out(m) for m in meals],
    )


@meal_plans_router.post(
    "/{public_id}/meals/{meal_date}/choose",
    auth=_CUSTOMER,
    response=PlanMealOut,
)
def choose_meal_endpoint(request, public_id: str, meal_date: DateType, payload: ChooseMealIn):
    """Pick a menu item for a plan meal. Cutoff: 20:00 Lagos the day before."""
    plan = _load_plan(request.auth, public_id)
    try:
        pm = choose_meal(plan, meal_date, payload.menu_item_id)
    except Exception as exc:
        _handle_service_error(exc)
    pm = PlanMeal.objects.select_related("chosen_menu_item").get(pk=pm.pk)
    return _plan_meal_out(pm)


@meal_plans_router.post(
    "/{public_id}/meals/{meal_date}/swap",
    auth=_CUSTOMER,
    response=PlanMealOut,
)
def swap_meal_endpoint(request, public_id: str, meal_date: DateType, payload: SwapMealIn):
    """Swap a chosen meal. Refunds/charges the delta."""
    plan = _load_plan(request.auth, public_id)
    try:
        pm = swap_meal(plan, meal_date, payload.menu_item_id)
    except Exception as exc:
        _handle_service_error(exc)
    pm = PlanMeal.objects.select_related("chosen_menu_item").get(pk=pm.pk)
    return _plan_meal_out(pm)


@meal_plans_router.post(
    "/{public_id}/cancel",
    auth=_CUSTOMER,
    response=MealPlanSummaryOut,
)
def cancel_meal_plan(request, public_id: str, payload: CancelPlanIn):
    """Cancel a plan. Remaining credits refunded to cash immediately."""
    plan = _load_plan(request.auth, public_id)
    try:
        cancelled = cancel_plan(plan, reason=payload.reason)
    except Exception as exc:
        _handle_service_error(exc)
    cancelled = MealPlan.objects.prefetch_related("meals").get(pk=cancelled.pk)
    return _plan_summary(cancelled)