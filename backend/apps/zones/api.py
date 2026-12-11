"""Public zone read endpoints.

No auth — customers browse zones before signing in.
"""
from __future__ import annotations

from ninja import Router, Schema

from apps.zones.models import Zone

zones_router = Router(tags=["zones"])


class CutoffOut(Schema):
    breakfast: str | None = None
    lunch: str | None = None
    dinner: str | None = None


class ServeTimeOut(Schema):
    breakfast: str | None = None
    lunch: str | None = None
    dinner: str | None = None


class ZoneOut(Schema):
    id: int
    name: str
    fee_kobo: int
    cutoff: CutoffOut
    serve_time: ServeTimeOut


def _time_str(t) -> str | None:
    return t.isoformat() if t else None


@zones_router.get("", response=list[ZoneOut])
def list_zones(request):
    """Active zones, ordered by name. Cacheable."""
    qs = Zone.objects.filter(is_active=True).order_by("name")
    return [
        ZoneOut(
            id=z.id,
            name=z.name,
            fee_kobo=z.fee_kobo,
            cutoff=CutoffOut(
                breakfast=_time_str(z.cutoff_breakfast),
                lunch=_time_str(z.cutoff_lunch),
                dinner=_time_str(z.cutoff_dinner),
            ),
            serve_time=ServeTimeOut(
                breakfast=_time_str(z.serve_time_breakfast),
                lunch=_time_str(z.serve_time_lunch),
                dinner=_time_str(z.serve_time_dinner),
            ),
        )
        for z in qs
    ]