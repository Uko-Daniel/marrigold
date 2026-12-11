"""Notification API for the customer (and any user's own feed).

No `from __future__ import annotations` — same rule as other endpoint modules.
"""
from django.db import models
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.core.enums import NotificationKind
from apps.notifications.models import Notification, NotificationPreference
from apps.users.auth import RoleBearer

notifications_router = Router(tags=["notifications"])

_ANY = RoleBearer()


# --- Schemas ---


class NotificationOut(Schema):
    id: int
    kind: str
    title: str
    body: str
    payload: dict
    link: str
    read: bool
    read_at: str | None
    created_at: str


class NotificationListOut(Schema):
    items: list[NotificationOut]
    total: int
    unread_count: int
    limit: int
    offset: int


class ReadAllOut(Schema):
    marked_read: int


class PreferencesOut(Schema):
    in_app_enabled: bool
    email_enabled: bool
    sms_enabled: bool
    whatsapp_enabled: bool
    marketing_email_enabled: bool


class PreferencesIn(Schema):
    email_enabled: bool | None = None
    sms_enabled: bool | None = None
    whatsapp_enabled: bool | None = None
    marketing_email_enabled: bool | None = None


# --- Helpers ---


def _to_out(n: Notification) -> NotificationOut:
    return NotificationOut(
        id=n.id,
        kind=n.kind,
        title=n.title,
        body=n.body,
        payload=n.payload or {},
        link=n.link,
        read=n.read_at is not None,
        read_at=n.read_at.isoformat() if n.read_at else None,
        created_at=n.created_at.isoformat(),
    )


def _active_notifications_qs(user, now):
    """Notifications visible to the user: not expired."""
    return Notification.objects.filter(user=user).filter(
        models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now)
    )


def _prefs_out(prefs: NotificationPreference) -> PreferencesOut:
    return PreferencesOut(
        in_app_enabled=prefs.in_app_enabled,
        email_enabled=prefs.email_enabled,
        sms_enabled=prefs.sms_enabled,
        whatsapp_enabled=prefs.whatsapp_enabled,
        marketing_email_enabled=prefs.marketing_email_enabled,
    )


# --- Endpoints ---


@notifications_router.get(
    "/notifications", auth=_ANY, response=NotificationListOut
)
def list_notifications(
    request,
    unread: bool | None = None,
    kind: str | None = None,
    limit: int = 20,
    offset: int = 0,
):
    """List the current user's notifications, newest first."""
    if limit < 1 or limit > 100:
        raise HttpError(400, "limit must be between 1 and 100")
    if offset < 0:
        raise HttpError(400, "offset must be >= 0")
    if kind is not None and kind not in NotificationKind.values:
        raise HttpError(400, f"invalid kind '{kind}'")

    now = timezone.now()
    qs = _active_notifications_qs(request.auth, now).order_by("-created_at")

    if unread is True:
        qs = qs.filter(read_at__isnull=True)
    elif unread is False:
        qs = qs.filter(read_at__isnull=False)

    if kind is not None:
        qs = qs.filter(kind=kind)

    total = qs.count()
    # unread_count is independent of filters — always "unread active" for this user
    unread_count = _active_notifications_qs(
        request.auth, now
    ).filter(read_at__isnull=True).count()

    page = list(qs[offset : offset + limit])
    return NotificationListOut(
        items=[_to_out(n) for n in page],
        total=total,
        unread_count=unread_count,
        limit=limit,
        offset=offset,
    )


@notifications_router.patch(
    "/notifications/{notification_id}/read",
    auth=_ANY,
    response=NotificationOut,
)
def mark_notification_read(request, notification_id: int):
    notif = Notification.objects.filter(
        pk=notification_id, user=request.auth
    ).first()
    if notif is None:
        raise HttpError(404, "notification not found")
    if notif.read_at is None:
        notif.read_at = timezone.now()
        notif.save(update_fields=["read_at"])
    return _to_out(notif)


@notifications_router.post(
    "/notifications/read-all", auth=_ANY, response=ReadAllOut
)
def mark_all_notifications_read(request):
    now = timezone.now()
    count = Notification.objects.filter(
        user=request.auth, read_at__isnull=True
    ).update(read_at=now)
    return ReadAllOut(marked_read=count)


@notifications_router.get(
    "/notification-preferences", auth=_ANY, response=PreferencesOut
)
def get_notification_preferences(request):
    prefs = NotificationPreference.for_user(request.auth)
    return _prefs_out(prefs)


@notifications_router.patch(
    "/notification-preferences", auth=_ANY, response=PreferencesOut
)
def update_notification_preferences(request, payload: PreferencesIn):
    prefs = NotificationPreference.for_user(request.auth)
    data = payload.model_dump(exclude_unset=True)

    changed: list[str] = []
    for field in (
        "email_enabled",
        "sms_enabled",
        "whatsapp_enabled",
        "marketing_email_enabled",
    ):
        if field in data and data[field] is not None:
            setattr(prefs, field, data[field])
            changed.append(field)

    if changed:
        # updated_at is auto_now — must be in update_fields to refresh
        prefs.save(update_fields=changed + ["updated_at"])

    return _prefs_out(prefs)