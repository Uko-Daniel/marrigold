"""Fixed-window rate limiting.

Usage from an endpoint:

    from apps.core.services.rate_limit import enforce_rate_limit
    enforce_rate_limit(
        f"login:{identifier}",
        window_seconds=15 * 60,
        max_attempts=5,
    )

Raises ``HttpError(429)`` when the limit is exceeded — Ninja returns
``{"detail": "too many requests..."}`` and the front end can distinguish
"try again later" from validation errors.

Design notes:

- **Fixed windows**, not sliding. Cheaper, simpler, good enough. A burst
  at a window boundary can allow up to 2× max in a short span; acceptable.
- **Atomic increment** via a DB transaction. Concurrent attempts in the
  same window cannot under-count.
- **Key convention:** ``<action>:<identifier>``. Examples:
  - ``login:+2348012345678`` (per-phone)
  - ``login:user@x.com`` (per-email)
  - ``topup:user:42``
  - ``order:user:42``
  - ``address-create:user:42``
- **Do not call from inside a long-running transaction.** The bucket write
  acquires a row lock; if the surrounding transaction runs for seconds,
  other attempts on the same key will queue. In practice the enclosing
  transaction should be the endpoint's own short-lived one.
"""
from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

from django.db import IntegrityError, transaction
from django.utils import timezone
from ninja.errors import HttpError

from apps.core.models import RateLimitBucket


def _floor_to_window(now: datetime, window_seconds: int) -> datetime:
    """Return the aligned start of ``now``'s window.

    E.g., with ``window_seconds=900`` (15 min) and now=14:37:22:
    floor to 14:30:00.
    """
    epoch = int(now.timestamp())
    floored_epoch = (epoch // window_seconds) * window_seconds
    return datetime.fromtimestamp(floored_epoch, tz=dt_timezone.utc)


def enforce_rate_limit(
    key: str,
    *,
    window_seconds: int,
    max_attempts: int,
    now: datetime | None = None,
) -> None:
    """Increment the counter for ``key`` in the current window.

    Raises ``HttpError(429)`` if the count would exceed ``max_attempts``.

    The increment is atomic — concurrent calls under the same key in the
    same window serialize via ``select_for_update``. The first call in a
    fresh window creates the bucket; subsequent calls find it and update
    the count.

    On any internal error other than the rate limit itself, **the caller
    is allowed through**. Rate limiting must never break the API if the
    DB is flaky — the fallback is "fail open, log loudly."
    """
    now = now or timezone.now()
    window_start = _floor_to_window(now, window_seconds)

    try:
        _enforce_atomic(key, window_start, window_seconds, max_attempts)
    except HttpError:
        # Rate limit exceeded — propagate as 429.
        raise
    except Exception as exc:
        # DB error, integrity race we can't recover from, etc.
        # Fail open and log — the request proceeds.
        import logging

        logging.getLogger(__name__).warning(
            "Rate limit check failed for key=%s: %s — failing open",
            key, exc,
        )


def _enforce_atomic(
    key: str,
    window_start: datetime,
    window_seconds: int,
    max_attempts: int,
) -> None:
    with transaction.atomic():
        try:
            bucket = (
                RateLimitBucket.objects
                .select_for_update()
                .get(key=key, window_start=window_start)
            )
        except RateLimitBucket.DoesNotExist:
            try:
                RateLimitBucket.objects.create(
                    key=key,
                    window_start=window_start,
                    window_seconds=window_seconds,
                    count=1,
                )
                return  # first attempt in window: allowed
            except IntegrityError:
                # Concurrent create — another request won the race.
                # Retry the lock-and-increment path.
                bucket = (
                    RateLimitBucket.objects
                    .select_for_update()
                    .get(key=key, window_start=window_start)
                )

        if bucket.count >= max_attempts:
            raise HttpError(
                429,
                f"too many attempts — try again in "
                f"{window_seconds // 60} minutes",
            )

        bucket.count += 1
        bucket.save(update_fields=["count", "updated_at"])
        
def cleanup_rate_limit_buckets(older_than_hours: int = 24) -> int:
    """Delete rate-limit buckets whose window ended more than N hours ago.

    Buckets are tiny (~100 bytes) but accumulate: thousands per day on
    an active deployment. A daily sweep keeps the table small enough
    that even without indexes the query planner doesn't break a sweat.

    Returns the number of rows deleted.
    """
    from datetime import timedelta

    from apps.core.models import RateLimitBucket

    cutoff = timezone.now() - timedelta(hours=older_than_hours)
    # A bucket is safe to delete once its window is fully past.
    # window_start + window_seconds + buffer < cutoff
    # Rather than computing window_end inline, delete by window_start +
    # a 2× window_seconds margin per row's stored duration.
    # Simpler: use window_start only, with a generous cutoff (24h) that
    # covers every window we use (max is 15 min = 0.25h).
    deleted, _ = RateLimitBucket.objects.filter(
        window_start__lt=cutoff
    ).delete()
    return deleted