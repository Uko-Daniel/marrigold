from __future__ import annotations

from django.db import connection
from ninja import NinjaAPI, Schema



class HealthOut(Schema):
    status: str


class ReadyOut(Schema):
    status: str
    db: str


api = NinjaAPI(
    urls_namespace="api",
    title="MarriGold API",
    version="0.1.0",
)


@api.get("/healthz", response=HealthOut, tags=["health"])
def healthz(request) -> HealthOut:
    return HealthOut(status="ok")


@api.get("/readyz", response=ReadyOut, tags=["health"])
def readyz(request) -> ReadyOut:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return ReadyOut(status="ok", db="ok")