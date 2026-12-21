"""OAuth test helpers: the SDK auth routes and the pages on a test pool, a claude.ai-like
registration, PKCE, a token minted straight into the DB.

Use with `TestClient(make_app(make_pool(url)), base_url=BASE_URL)` inside `with`: the app
lifespan opens and closes the pool in the client's event loop.
"""

import asyncio
import base64
import hashlib
import secrets
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from mcp.server.auth.routes import create_auth_routes
from psycopg_pool import AsyncConnectionPool
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app.mcp.server import AUTH
from app.oauth import metadata, pages, store
from app.oauth.config import RESOURCE
from app.oauth.provider import Provider

BASE_URL = "https://localhost"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
# What claude.ai sends to `/register` (a public client with PKCE).
CLAUDE = {
    "client_name": "Claude",
    "redirect_uris": [CALLBACK],
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "token_endpoint_auth_method": "none",
}


def make_app(pool: AsyncConnectionPool) -> Starlette:
    """Starlette with `metadata.routes`, the SDK auth routes over `Provider` with the server's
    `AUTH` options, and `pages.routes`; `pool` (closed) is opened by the app lifespan."""

    @asynccontextmanager
    async def lifespan(_: Starlette):
        async with pool:
            yield

    provider = Provider(lambda: pool)
    routes = create_auth_routes(
        provider,
        issuer_url=AUTH.issuer_url,
        client_registration_options=AUTH.client_registration_options,
        revocation_options=AUTH.revocation_options,
    )
    # The metadata routes first, as the server puts them (they shadow the SDK ones).
    return Starlette(routes=metadata.routes() + routes + pages.routes(provider), lifespan=lifespan)


def register(client: TestClient, **meta: Any):
    """POST `/register` with the claude.ai metadata, `meta` overriding (None drops a key)."""
    body = {k: v for k, v in {**CLAUDE, **meta}.items() if v is not None}
    return client.post("/register", json=body)


def mint_token(url: str, scopes: list[str], client_id: str = "c1") -> str:
    """An access token (with its refresh, a new family) written straight to the DB for
    `client_id` (stored if new), as `/token` would issue it; returns the access value."""
    access = secrets.token_urlsafe(32)
    grant = {
        "client_id": client_id,
        "subject": "1",  # reader 1, as `check_login` returns it
        "scopes": scopes,
        "requested_scopes": scopes,
        "resource": RESOURCE,
    }

    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            await store.add_client(conn, client_id, {"client_id": client_id})
            await store.add_pair(conn, access, secrets.token_urlsafe(32), grant)

    asyncio.run(run())
    return access


def bearer(token: str) -> dict[str, str]:
    """The `Authorization` header for `token`."""
    return {"Authorization": f"Bearer {token}"}


def pkce() -> tuple[str, str]:
    """A PKCE pair `(verifier, S256 challenge)`."""
    verifier = secrets.token_urlsafe(48)
    sha = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(sha).decode().rstrip("=")
