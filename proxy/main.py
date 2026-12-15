"""devopsiq model gateway — an OpenAI-compatible proxy in front of ModelGo.

Why this exists: devopsiq ships to users with ZERO setup — no API key on
their machine. This service holds the single real MODELGO_API_KEY (server
side only) and forwards the agent's OpenAI-format chat requests to
api.modelgo.ai, streaming the answer straight back. Users point the agent
at this gateway; power users who prefer their own key skip it entirely.

What it adds on top of a raw passthrough:

- **Rate limiting** — a per-client sliding window (RATE_LIMIT_PER_MIN, 30/min
  default) answering 429 with a Retry-After header, which the agent's retry
  logic already honors.
- **Optional client token** — set PROXY_API_TOKEN and every request must
  carry `Authorization: Bearer <token>` (the shipped agent sends CLIENT_TOKEN
  from agent/agent.py). Rotating that value in one place cuts off abusive
  copies of the shipped token without touching the real ModelGo key.
- **Streaming passthrough** — SSE chunks are relayed as they arrive, so the
  REPL still streams; non-streaming JSON bodies pass through unchanged.
- **Nothing logged but counts** — request bodies (user prompts, tool output)
  are never written to disk or logs; only status codes hit stdout via uvicorn.

Run locally:  MODELGO_API_KEY=sk-... uvicorn main:app --port 8000
Run in Docker: see proxy/Dockerfile and the deploy notes in proxy/README.md.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

# Response headers we must not relay verbatim: hop-by-hop hops plus framing
# that StreamingResponse/FastAPI compute themselves.
_DROP_RESPONSE_HEADERS = {
    "connection", "keep-alive", "transfer-encoding", "te", "trailer",
    "upgrade", "proxy-authenticate", "proxy-authorization",
    "content-length", "content-encoding", "date", "server",
}


def _client_ip(request: Request) -> str:
    """Client identity for rate limiting: X-Forwarded-For's first hop when a
    trusted reverse proxy provided it, otherwise the direct peer address."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _json_error(status: int, message: str,
                retry_after: str | None = None) -> JSONResponse:
    """OpenAI-shaped error body, so SDK clients surface a readable message."""
    headers = {"Retry-After": retry_after} if retry_after else None
    return JSONResponse(
        {"error": {"message": message, "type": "gateway_error", "code": status}},
        status_code=status,
        headers=headers,
    )


class _RateLimiter:
    """Per-client sliding window, in memory (single-process deployments).

    Tracks the timestamps of admitted requests per client and admits a new
    one only when fewer than `limit` happened in the last 60 seconds.
    check() consumes a slot and returns the seconds the client must wait
    (for Retry-After) or None when admitted.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, client: str) -> float | None:
        now = time.monotonic()
        window = self._hits[client]
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= self.limit:
            retry_after = max(60.0 - (now - window[0]), 1.0)
            if not window:  # fully expired: forget the client entirely
                self._hits.pop(client, None)
            return retry_after
        window.append(now)
        if len(self._hits) > 10_000:  # blunt guard against unbounded growth
            self._hits.clear()
        return None


def create_app() -> FastAPI:
    """Build the gateway from the current environment (tests build isolated
    instances with their own settings)."""

    upstream_base = os.getenv(
        "MODELGO_UPSTREAM_URL", "https://api.modelgo.ai/v1"
    ).rstrip("/")
    server_key = os.getenv("MODELGO_API_KEY", "")
    client_token = os.getenv("PROXY_API_TOKEN", "")

    # Token rotation + revocation (gateway hardening):
    # - PROXY_API_TOKENS_PREVIOUS  — comma-separated still-valid tokens
    #   from the last rotation (grace window for clients that have not
    #   updated yet);
    # - REVOKED_CLIENT_TOKENS      — comma-separated tokens that are
    #   REFUSED even if they match an otherwise-valid token (a leaked
    #   credential is cut off the moment it is noticed, without waiting
    #   for rotation to propagate).
    # Valid = current or previous, minus revoked. Comparison is
    # constant-time per candidate (secrets should not be compared with ==).
    previous_tokens = {
        t.strip() for t in
        os.getenv("PROXY_API_TOKENS_PREVIOUS", "").split(",") if t.strip()
    }
    revoked_tokens = {
        t.strip() for t in
        os.getenv("REVOKED_CLIENT_TOKENS", "").split(",") if t.strip()
    }
    valid_tokens = ({client_token} | previous_tokens) - revoked_tokens \
        if client_token else set()

    # Abuse guard: an oversized request body is refused before any
    # processing (MAX_BODY_BYTES, default 2 MiB — chat requests are small).
    max_body = int(os.getenv("MAX_BODY_BYTES", str(2 * 1024 * 1024)))
    limit = max(1, int(os.getenv("RATE_LIMIT_PER_MIN", "30")))
    timeout = httpx.Timeout(
        float(os.getenv("UPSTREAM_TIMEOUT", "300")), connect=10.0
    )

    limiter = _RateLimiter(limit)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.http = httpx.AsyncClient(timeout=timeout)
        try:
            yield
        finally:
            await app.state.http.aclose()

    app = FastAPI(title="devopsiq model gateway", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "upstream": upstream_base}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        if not server_key:
            return _json_error(
                502, "The gateway has no MODELGO_API_KEY configured."
            )
        if client_token:
            auth = request.headers.get("authorization", "")
            provided = auth[7:] if auth.startswith("Bearer ") else ""
            if not provided or not any(
                hmac.compare_digest(
                    hashlib.sha256(provided.encode()).digest(),
                    hashlib.sha256(t.encode()).digest())
                for t in valid_tokens
            ):
                revoked = provided and any(
                    hmac.compare_digest(
                        hashlib.sha256(provided.encode()).digest(),
                        hashlib.sha256(t.encode()).digest())
                    for t in revoked_tokens if t
                )
                return _json_error(
                    401,
                    "Client token has been revoked."
                    if revoked else "Invalid or missing client token.",
                )
        body = await request.body()
        if len(body) > max_body:
            return _json_error(
                413, f"Request body exceeds {max_body} bytes."
            )
        wait = limiter.check(_client_ip(request))
        if wait is not None:
            return _json_error(
                429, "Rate limit exceeded — slow down.",
                retry_after=str(int(wait)),
            )

        body = await request.body()
        upstream_request = app.state.http.build_request(
            "POST",
            f"{upstream_base}/chat/completions",
            content=body,
            headers={
                "Authorization": f"Bearer {server_key}",
                "Content-Type": request.headers.get(
                    "content-type", "application/json"
                ),
                "Accept": request.headers.get("accept", "application/json"),
                # Only offer encodings aiter_bytes() can decode — we relay
                # DECODED bytes (see below), so anything else would lie.
                "Accept-Encoding": "gzip, deflate",
            },
        )
        try:
            upstream = await app.state.http.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            return _json_error(
                502, f"Upstream request failed: {type(exc).__name__}"
            )

        relayed = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() not in _DROP_RESPONSE_HEADERS
        }
        # Relay DECODED bytes: aiter_bytes() transparently decompresses
        # gzip/deflate, and _DROP_RESPONSE_HEADERS removes the matching
        # content-encoding header — so clients receive plain bytes that
        # match the advertised encoding. (aiter_raw() would forward the
        # compressed bytes while the dropped header told clients the body
        # was identity-encoded — a UTF-8 decode crash for SDK clients.)
        return StreamingResponse(
            upstream.aiter_bytes(),
            status_code=upstream.status_code,
            headers=relayed,
            background=BackgroundTask(upstream.aclose),
        )

    return app


# Module-level app for `uvicorn main:app`; tests call create_app() instead.
app = create_app()
