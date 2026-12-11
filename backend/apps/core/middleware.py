"""ETag + Cache-Control middleware for whitelisted public read endpoints.

Whitelist approach — sensitive endpoints (orders, wallet, auth) are
excluded by design. If you add a new public GET that should be cached,
add its path prefix here.

Response phase runs before CommonMiddleware, so the ETag hashes the
actual response body (before Content-Length is added — irrelevant to hash,
but keeps the pipeline predictable).
"""
from __future__ import annotations

import hashlib

from django.http import HttpResponse


class ETagMiddleware:
    # (path_prefix, max_age_seconds). Matched with startswith.
    # Order does not matter; longest prefixes are checked but we just iterate.
    CACHED_PATHS: tuple[tuple[str, int], ...] = (
        ("/api/menu", 300),   # menu changes rarely; 5 min at the edge is safe
        ("/api/zones", 300),  # zone config changes rarely
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if request.method != "GET" or response.status_code != 200:
            return response

        cache_control: str | None = None
        for prefix, max_age in self.CACHED_PATHS:
            if request.path.startswith(prefix):
                cache_control = (
                    f"public, max-age={max_age}, stale-while-revalidate=60"
                )
                break

        if cache_control is None:
            return response

        etag = '"' + hashlib.md5(response.content).hexdigest() + '"'
        if_none_match = request.headers.get("If-None-Match", "")

        if if_none_match == etag:
            return HttpResponse(
                status=304,
                headers={"ETag": etag, "Cache-Control": cache_control},
            )

        response["ETag"] = etag
        response["Cache-Control"] = cache_control
        return response