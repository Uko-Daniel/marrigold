from __future__ import annotations

from django.db import models


class MealWindow(models.TextChoices):
    BREAKFAST = "breakfast", "Breakfast"
    LUNCH = "lunch", "Lunch"
    DINNER = "dinner", "Dinner"


class AddressKind(models.TextChoices):
    CAMPUS = "campus", "Campus"
    OFF_CAMPUS = "off_campus", "Off-campus"


class DeliveryMethod(models.TextChoices):
    CAMPUS_BATCH = "campus_batch", "Campus batch"
    IN_HOUSE_RIDER = "in_house_rider", "In-house rider"
    SELF_PICKUP = "self_pickup", "Self pickup"
    CHOWDECK = "chowdeck", "Chowdeck"
    # Reserved for future Relay integration; not wired.
    RELAY = "relay", "Relay"


class RiderKind(models.TextChoices):
    IN_HOUSE = "in_house", "In-house"
    CAMPUS_RUNNER = "campus_runner", "Campus runner"
    CHOWDECK_SYNC = "chowdeck_sync", "Chowdeck sync"


class BaseUnit(models.TextChoices):
    GRAM = "g", "gram"
    MILLILITER = "ml", "milliliter"
    PIECE = "pcs", "piece"


class StockReason(models.TextChoices):
    DELIVERY = "delivery", "Delivery"
    CONSUMED = "consumed", "Consumed"
    ADJUSTMENT = "adjustment", "Adjustment"
    LOSSES = "losses", "Losses"
    
class PromoKind(models.TextChoices):
    PERCENTAGE = "percentage", "Percentage"
    FIXED = "fixed_kobo", "Fixed (kobo)"


class RiderVehicle(models.TextChoices):
    BIKE = "bike", "Bike"
    BICYCLE = "bicycle", "Bicycle"
    CAR = "car", "Car"
    WALKING = "walking", "Walking"
    
class OrderState(models.TextChoices):
    DRAFT = "draft", "Draft"
    PLACED = "placed", "Placed"
    ACCEPTED = "accepted", "Accepted"
    PREPARING = "preparing", "Preparing"
    READY = "ready", "Ready"
    DISPATCHED = "dispatched", "Dispatched"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"
    REFUNDED = "refunded", "Refunded"


class BatchState(models.TextChoices):
    PENDING = "pending", "Pending"
    COOKING = "cooking", "Cooking"
    READY = "ready", "Ready"
    DISPATCHED = "dispatched", "Dispatched"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"


class DeliveryState(models.TextChoices):
    UNASSIGNED = "unassigned", "Unassigned"
    ASSIGNED = "assigned", "Assigned"
    PICKED_UP = "picked_up", "Picked up"
    DELIVERED = "delivered", "Delivered"
    CANCELLED = "cancelled", "Cancelled"
    
class MenuAvailabilityState(models.TextChoices):
    AVAILABLE = "available", "Available"
    SOLD_OUT = "sold_out", "Sold out"
    NOT_OFFERED = "not_offered", "Not offered"
    
class CoinKind(models.TextChoices):
    CASH = "cash", "Cash"
    BONUS = "bonus", "Bonus"
    MEAL_PLAN = "meal_plan", "Meal plan"


class CoinSourceKind(models.TextChoices):
    TOPUP = "topup", "Top-up"
    PROMO_BONUS = "promo_bonus", "Promo bonus"
    REVIEW_BONUS = "review_bonus", "Review bonus"
    REFERRAL_BONUS = "referral_bonus", "Referral bonus"
    ORDER_REFUND = "order_refund", "Order refund"
    MEAL_PLAN_PURCHASE = "meal_plan_purchase", "Meal plan purchase"
    MEAL_PLAN_REFUND = "meal_plan_refund", "Meal plan refund"
    MANUAL_GRANT = "manual_grant", "Manual grant"
    WITHDRAWAL_REVERSAL = "withdrawal_reversal", "Withdrawal reversal"
    DIRECT_ORDER_PAYMENT = "direct_order_payment", "Direct order payment"


class CoinTransactionKind(models.TextChoices):
    GRANT = "grant", "Grant"
    SPEND = "spend", "Spend"
    REFUND = "refund", "Refund"
    WITHDRAWAL = "withdrawal", "Withdrawal"
    EXPIRE = "expire", "Expire"
    ADJUST = "adjust", "Adjust"


class ReservationState(models.TextChoices):
    ACTIVE = "active", "Active"
    CAPTURED = "captured", "Captured"
    VOIDED = "voided", "Voided"
    EXPIRED = "expired", "Expired"
    
class PaymentMethod(models.TextChoices):
    WALLET = "wallet", "Wallet"
    DIRECT_PAYSTACK = "direct_paystack", "Direct Paystack"
    HYBRID = "hybrid", "Hybrid"
    MEAL_PLAN = "meal_plan", "Meal plan"
    CHOWDECK = "chowdeck", "Chowdeck (external)"
    
class OrderSource(models.TextChoices):
    MARRIGOLD = "marrigold", "MarriGold"
    CHOWDECK = "chowdeck", "Chowdeck"
    
class MenuKind(models.TextChoices):
    BASE = "base", "Base"
    ADDON = "addon", "Addon"
    COMBO = "combo", "Combo"
    
class WithdrawalState(models.TextChoices):
    PENDING = "pending", "Pending"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    
class PaymentState(models.TextChoices):
    INITIATED = "initiated", "Initiated"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"
    ABANDONED = "abandoned", "Abandoned"


class PaymentPurpose(models.TextChoices):
    TOPUP = "topup", "Wallet top-up"
    DIRECT_ORDER = "direct_order", "Direct order payment"
    
class NotificationKind(models.TextChoices):
    ORDER_PLACED = "order_placed", "Order placed"
    ORDER_CANCELLED = "order_cancelled", "Order cancelled"
    ORDER_PREPARING = "order_preparing", "Order preparing"
    ORDER_READY = "order_ready", "Order ready"
    ORDER_DISPATCHED = "order_dispatched", "Order dispatched"
    ORDER_DELIVERED = "order_delivered", "Order delivered"
    PAYMENT_SUCCEEDED = "payment_succeeded", "Payment succeeded"
    PAYMENT_FAILED = "payment_failed", "Payment failed"
    WITHDRAWAL_SUCCEEDED = "withdrawal_succeeded", "Withdrawal succeeded"
    WITHDRAWAL_FAILED = "withdrawal_failed", "Withdrawal failed"
    BONUS_EXPIRING_D14 = "bonus_expiring_d14", "Bonus expiring (14 days)"
    BONUS_EXPIRING_D3 = "bonus_expiring_d3", "Bonus expiring (3 days)"
    BONUS_EXPIRING_D1 = "bonus_expiring_d1", "Bonus expiring (1 day)"
    BONUS_EXPIRED = "bonus_expired", "Bonus expired"
    PASSWORD_CHANGED = "password_changed", "Password changed"


class NotificationDeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"
    SKIPPED = "skipped", "Skipped"
    
class PricingBasis(models.TextChoices):
    COIN = "coin", "Coin"
    CARD = "card", "Card"
    
class MealPlanState(models.TextChoices):
    ACTIVE = "active", "Active"
    CANCELLED = "cancelled", "Cancelled"
    COMPLETED = "completed", "Completed"
    EXPIRED = "expired", "Expired"


class PlanMealState(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    CHOSEN = "chosen", "Chosen"
    FULFILLED = "fulfilled", "Fulfilled"
    CANCELLED = "cancelled", "Cancelled"