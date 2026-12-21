"""`Provider`: the SDK OAuth provider protocol on the DB (`docs/architecture/oauth.md`).

`Provider(pool)` takes a pool getter (`app.mcp.server.pool` in prod, a fixture pool in tests);
every method runs in `async with pool().connection()` (commit on a clean exit).
"""

import hmac
import secrets
import unicodedata
from collections.abc import Callable

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.common.state import get_state
from app.oauth import config, store
from app.oauth.scopes import OFFLINE, TG_SCOPES

# Input bounds (code constants, «State keys»): a client name, the stored client `scope`
# string and the auth-method value written to `oauth_events`.
NAME_MAX = 64
SCOPE_MAX = 512
AUTH_METHOD_MAX = 40
# Right-to-left letters could make a client name read differently on the consent page.
RTL = ("R", "AL")
# The resource owner: `str(readers.id)` of the one reader (`app/mcp/tools/status.py` `READER`).
SUBJECT = "1"
# `client_id` and `subject` of the legacy `MCP_TOKEN` Bearer (also the path secret via Caddy).
LEGACY = "legacy"
# Pending `params` copied into the code row and back into the SDK `AuthorizationCode`.
CODE_PARAMS = ("resource", "code_challenge", "redirect_uri", "redirect_uri_provided_explicitly")


def clean_name(name: str | None) -> str | None:
    """Printable characters only (no control, format or bidi marks, no RTL letters), trimmed
    to `NAME_MAX`; nothing left → None."""
    if name is None:
        return None
    kept = "".join(c for c in name if c.isprintable() and unicodedata.bidirectional(c) not in RTL)
    return kept.strip()[:NAME_MAX].strip() or None


class Provider:
    def __init__(self, pool: Callable[[], AsyncConnectionPool]):
        self.pool = pool

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        async with self.pool().connection() as conn:
            info = await store.get_client(conn, client_id)
        return None if info is None else OAuthClientInformationFull.model_validate(info)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """DCR («Registration (DCR)»): one allowed redirect URI, auth method `none` only (else
        an `oauth_events` row), stored scope = sent ∪ `tg:*` ∪ `offline_access`, a clean name,
        no `logo_uri` / `client_uri` / `jwks_uri`, the per-minute and client-count limits.
        `client_info` is changed in place, so the SDK answers with what is stored."""
        uris = [str(uri) for uri in client_info.redirect_uris or []]
        async with self.pool().connection() as conn:
            refusal = await _register(conn, client_info, uris)
        if refusal is not None:
            raise refusal

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """`/authorize` after the SDK checks («Authorize»): window closed → `access_denied`;
        foreign resource → `invalid_target` (none → `config.RESOURCE`); `oauth_pending_max`
        live rows → `temporarily_unavailable`; scopes ∩ (`tg:*` ∪ `offline_access`), none
        requested → `tg:*`. Stores a pending row (`digest(tx)`), returns the login page URL.
        Refusals write nothing."""
        known = (*TG_SCOPES, OFFLINE)
        asked = TG_SCOPES if params.scopes is None else params.scopes
        pending = params.model_dump(mode="json") | {
            "scopes": [s for s in dict.fromkeys(asked) if s in known],
            "resource": config.RESOURCE,
        }
        tx = secrets.token_urlsafe(32)
        async with self.pool().connection() as conn:
            refusal = await _authorize(conn, client.client_id, params.resource, tx, pending)
        if refusal is not None:
            raise refusal
        return f"{config.PUBLIC_URL}/login?tx={tx}"

    async def grant(self, conn: AsyncConnection, pending: dict, scopes: list[str]) -> str:
        """Consent («Tokens»): write a code (`oauth_code_s`) for the consumed `pending` row and
        return the client's callback with `code` and `state`. Granted = the requested scopes
        (request order) that are in `scopes`, plus `offline_access` if requested (no box).
        Runs in the caller's transaction."""
        params = pending["params"]
        asked = params["scopes"]
        granted = [s for s in asked if s in scopes or s == OFFLINE]
        code = secrets.token_urlsafe(32)
        grant = {
            "client_id": pending["client_id"],
            "subject": SUBJECT,
            "scopes": granted,
            "requested_scopes": asked,
            **{k: params[k] for k in CODE_PARAMS},
        }
        await store.add_code(conn, code, grant)
        return construct_redirect_uri(params["redirect_uri"], code=code, state=params["state"])

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        """The unused, unexpired code; else None, and the tokens issued from this code are
        revoked (a replay; also when cleanup already deleted the used row, a no-op for a code
        that never issued tokens)."""
        async with self.pool().connection() as conn:
            row = await store.get_code(conn, authorization_code)
            if row is None or row["used_at"] is not None:
                await store.revoke_code(conn, authorization_code)
                return None
        return AuthorizationCode(
            code=authorization_code,
            **{k: row[k] for k in ("client_id", "subject", "scopes", "expires_at", *CODE_PARAMS)},
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        """Consume the code atomically (else `invalid_grant`: a parallel exchange won) and
        issue an access + refresh pair in a new family; `scope` = the granted scopes."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        async with self.pool().connection() as conn:
            row = await store.use_code(conn, authorization_code.code)
            if row is not None:
                await store.add_pair(conn, access, refresh, row)
                expires_in = await get_state(conn, "oauth_access_s")
        if row is None:
            raise TokenError("invalid_grant", "authorization code was already used or expired")
        return OAuthToken(
            access_token=access,
            expires_in=expires_in,
            scope=" ".join(row["scopes"]),
            refresh_token=refresh,
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        """Unused → the token; used within `refresh_grace_s` by the same client, grace unused →
        the token too; any other reuse revokes the family (and its access tokens) → None.
        `scopes` = requested ∪ granted, so the SDK check passes for the original request."""
        async with self.pool().connection() as conn:
            row = await store.get_token(conn, refresh_token, "refresh")
            if row is None:
                return None
            if row["used_at"] is not None and not (
                row["in_grace"] and row["client_id"] == client.client_id
            ):
                await store.revoke_family(conn, row["family_id"])
                return None
        return RefreshToken(
            token=refresh_token,
            scopes=list(dict.fromkeys([*row["requested_scopes"], *row["scopes"]])),
            **{k: row[k] for k in ("client_id", "expires_at", "resource", "subject")},
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        """Rotate (or take the one grace) and issue a new pair in the same family; granted =
        `scopes` ∩ the family's granted scopes (granted order). Lost race → `invalid_grant`."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        async with self.pool().connection() as conn:
            row = await store.rotate(conn, refresh_token.token) or await store.use_grace(
                conn, refresh_token.token, client.client_id
            )
            if row is not None:
                row["scopes"] = [s for s in row["scopes"] if s in scopes]
                await store.add_pair(conn, access, refresh, row, row["family_id"])
                expires_in = await get_state(conn, "oauth_access_s")
        if row is None:
            raise TokenError("invalid_grant", "refresh token was already used")
        return OAuthToken(
            access_token=access,
            expires_in=expires_in,
            scope=" ".join(row["scopes"]),
            refresh_token=refresh,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        """Every call reads the DB (no cache). The legacy `MCP_TOKEN` (digest compared in
        constant time) → the legacy token while `state.legacy_enabled` and before
        `state.legacy_until`, else None; otherwise a live (unexpired, unrevoked) access row."""
        legacy = config.LEGACY_DIGEST is not None and hmac.compare_digest(
            store.digest(token), config.LEGACY_DIGEST
        )
        async with self.pool().connection() as conn:
            if legacy:
                if not await _legacy_on(conn):
                    return None
                return AccessToken(
                    token=token,
                    client_id=LEGACY,
                    subject=LEGACY,
                    scopes=list(TG_SCOPES),
                    resource=config.RESOURCE,
                )
            row = await store.get_token(conn, token, "access")
        if row is None:
            return None
        return AccessToken(
            token=token,
            **{k: row[k] for k in ("client_id", "subject", "scopes", "expires_at", "resource")},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        """`/revoke` (after the SDK matched the client): the token's whole family, access and
        refresh. Nothing for legacy, a dead or an unknown token."""
        if token.client_id == LEGACY:
            return
        kind = "refresh" if isinstance(token, RefreshToken) else "access"
        async with self.pool().connection() as conn:
            row = await store.get_token(conn, token.token, kind)
            if row is not None:
                await store.revoke_family(conn, row["family_id"])


async def _legacy_on(conn: AsyncConnection) -> bool:
    """`state.legacy_enabled` and (`legacy_until` null or later than the DB `now()`)."""
    if not await get_state(conn, "legacy_enabled"):
        return False
    until = await get_state(conn, "legacy_until")
    if until is None:
        return True
    return (await (await conn.execute(store.IS_FUTURE, (until,))).fetchone())[0]


async def _authorize(
    conn: AsyncConnection, client_id: str, resource: str | None, tx: str, pending: dict
) -> AuthorizeError | None:
    """Check and store the pending row; a refusal is returned, not raised: `AuthorizeError` is
    a frozen dataclass and breaks the connection context manager's exit."""
    if not await store.login_open(conn):
        return AuthorizeError("access_denied", "Login is closed. Ask the owner to open it")
    if resource is not None and not config.same_resource(resource):
        return AuthorizeError("invalid_target", f"Only {config.RESOURCE} is served")
    if not await store.add_pending(conn, tx, client_id, pending):
        return AuthorizeError("temporarily_unavailable", "Too many logins. Retry later")
    return None


async def _register(
    conn: AsyncConnection, client_info: OAuthClientInformationFull, uris: list[str]
) -> RegistrationError | None:
    """Check and store the client; a refusal is returned, not raised, so the event commits."""
    if len(uris) != 1 or uris[0] not in await get_state(conn, "oauth_redirect_uris"):
        return RegistrationError(
            "invalid_redirect_uri", "Exactly one redirect URI of the allowed list is accepted"
        )
    method = client_info.token_endpoint_auth_method
    if method != "none":
        detail = f"auth_method={str(method)[:AUTH_METHOD_MAX]}"
        await store.event(conn, "register", client_info.client_id, False, detail)
        return RegistrationError(
            "invalid_client_metadata", "Only token_endpoint_auth_method 'none' is accepted"
        )
    sent = (client_info.scope or "").split()
    scope = " ".join(dict.fromkeys([*sent, *TG_SCOPES, OFFLINE]))
    if len(scope) > SCOPE_MAX:
        return RegistrationError("invalid_client_metadata", f"scope is over {SCOPE_MAX} chars")
    if await store.recent_clients(conn) >= await get_state(conn, "oauth_register_per_min"):
        return RegistrationError("invalid_client_metadata", "Too many registrations. Retry later")
    client_info.scope = scope
    client_info.client_name = clean_name(client_info.client_name)
    client_info.logo_uri = client_info.client_uri = client_info.jwks_uri = None
    info = client_info.model_dump(mode="json", exclude_none=True)
    if not await store.add_client(conn, client_info.client_id, info):
        return RegistrationError("invalid_client_metadata", "Too many clients. Retry later")
    return None
