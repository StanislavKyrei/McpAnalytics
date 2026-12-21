# OAuth authorization of MCP

Source: concept «Access, security, deployment» (MCP access) and «Decisions» (Access, MCP). Added in P13. On a mismatch the code is right; fix this topic in the same change. `A<n>`/`N<n>` = a row of `docs/audit/known-issues.md`. Caddy, env and scripts in general: `deploy.md`; tables in general: `database.md`; tools and the call log: `mcp-tools.md`.

## Purpose
- An own OAuth 2.1 authorization server inside the `mcp` service, built on the SDK `mcp` 2.3.0 `auth_server_provider`, for the claude.ai connector (web, Desktop, phone): dynamic client registration (DCR), `/authorize` with a one-shot login window, password + TOTP, consent, PKCE S256 codes, rotating refresh tokens, revocation, scopes per tool, write limits, caller identity in `tool_calls`. Reason: the Anthropic IPs are shared by every claude.ai user, so the IP filter alone guards nothing and the path / header secret was the only guard.
- Legacy access (path secret `/<MCP_PATH_SECRET>/mcp`, `MCP_TOKEN` Bearer) keeps working, now checked by the app, not by Caddy; P14 removes it.
- Not here: CIMD, encrypted client secrets, a web session after consent, backup codes, a `channels` split into read/admin, `required_scopes`, `valid_scopes`, an entrypoint for `mcp`, a DNS-rebinding check in the app. No new dependency besides `cryptography` (direct, already locked via `pyjwt[crypto]`; `python-multipart` comes with `mcp`). No LLM, no model keys.
- Never: a secret in `state`, logs, errors, `tool_calls` or `oauth_events`; absolute URLs built from `Host` / `X-Forwarded-*` (only from `MCP_PUBLIC_URL`); rendering or fetching `logo_uri`, `client_uri`, `jwks_uri`.

## Package layout
- `app/oauth/config.py` — env read at import: `PUBLIC_URL` (`public_url(env)`), `ISSUER`, `RESOURCE`, `same_resource(resource)` (SDK bearer-check comparison: `AnyHttpUrl`, trailing slash ignored; invalid → False), `LEGACY_DIGEST` (`legacy_digest(env)`: sha256 hex of `MCP_TOKEN`, None if under `LEGACY_MIN` 32 chars), Fernet (`fernet` = `load_fernet(env)`, or None).
- `app/oauth/scopes.py` — tool → scope map, `needed(tool, action)`, `require_scope`.
- `app/oauth/store.py` — all OAuth SQL: `digest()`, events, clients, window, pending, codes, tokens, cleanup.
- `app/oauth/provider.py` — `Provider(pool)`: the SDK provider protocol + `grant(conn, pending, scopes)`. `pool` is a getter (`app.mcp.server.pool` in prod, a fixture pool in tests); every method runs in `async with pool().connection()`.
- `app/oauth/secret.py` — async `hash_password`, `check_password(pw, stored | None)` (scrypt), TOTP (`new_totp_secret`, `b32`, `totp_code`, `check_totp` → step or None, `otpauth_uri`), Fernet `encrypt` / `decrypt` via `config.fernet` (None → `RuntimeError`).
- `app/oauth/login.py` — `ip_key`, `count_attempt`, `check_login`; `add_user`, `reset_user`, `unlock` for the CLI (all SQL of `users`, `login_attempts`).
- `app/oauth/pages.py` — `routes(provider)`: `/login`, `/consent`; frame `page`, `esc`, `HEADERS`, `COOKIE`.
- `app/oauth/metadata.py` — `routes()` (AS metadata and PRM, `AS_PATH`, `PRM_PATH`), builders `auth_server(issuer)`, `protected_resource(resource, issuer)`.
- `app/cli/oauth.py` (run in the `mcp` container), wrapper `ops/oauth.sh`.
- Wiring in `app/mcp/server.py`; scope check, write limit and identity in `app/mcp/calllog.py` `logged` / `_insert`; `channels` checks its action in `tools/channels.py`.
- Tests: helper `tests/oauth_util.py` — `make_app(pool)` = Starlette(`metadata.routes()` + SDK `create_auth_routes(provider, …)` with the options of `server.AUTH` + `pages.routes(provider)`; `pool` closed, opened by the app lifespan), `pkce()`, `register(client, **meta)` (claude.ai metadata, None drops a key), `mint_token(url, scopes, …)`, `bearer(token)` (the header); TestClient `base_url="https://localhost"`; `MCP_PUBLIC_URL` default `https://localhost`. Files: `test_oauth_store.py`, `test_oauth_scopes.py`, `test_oauth_provider.py` (DCR, authorize), `test_oauth_tokens.py` (code, refresh, access, revoke), `test_oauth_secret.py`, `test_oauth_login.py`, `test_cli_oauth.py`, `test_oauth_pages.py`, `test_oauth_flow.py`, `test_oauth_metadata.py`; `test_mcp_http.py` grows.

## Flows
1. Discovery: claude.ai calls `/mcp` without a token → 401 with `WWW-Authenticate: Bearer error="invalid_token", error_description, resource_metadata=<…/.well-known/oauth-protected-resource/mcp>`; reads PRM, then AS metadata («Metadata»).
2. DCR: `POST /register` («Registration (DCR)») → `client_id`, no secret.
3. Authorize: the browser opens `/authorize`; the SDK validates the client, redirect URI and scope, then `Provider.authorize()` checks the window, resource and pending cap, writes a pending row and redirects to `<MCP_PUBLIC_URL>/login?tx=<tx>` («Authorize»).
4. Login: GET `/login` sets the `tx` cookie and a CSRF; POST `/login` checks limits, Origin, CSRF, password + TOTP, sets `login_ok_at`, 303 → `/consent` («Login», «Pages»).
5. Consent: the owner checks the scopes; POST consumes the pending row, `Provider.grant` writes a 60 s code, the window closes, 303 to the client's callback with `code` and `state` from the DB.
6. Token: `POST /token` (`authorization_code`, PKCE S256) → access (1 h) + refresh (30 d) in a new family («Tokens»).
7. `/mcp`: Bearer access token → `load_access_token` (DB lookup every call) → scope check and write limit per tool («Scopes», «Write limits»); `tool_calls` gets `client_id`, `subject`.
8. Refresh: `POST /token` (`refresh_token`) → rotation, a new pair in the same family; replay outside the grace kills the family.
9. Revoke: `POST /revoke` with an access or refresh token → the whole family is revoked; `ops/oauth.sh revoke-all` revokes everything.

## SDK facts (`mcp` 2.3.0)
Verified by the author on 2.3.0 (dev image `/opt/venv/lib/python3.13/site-packages/mcp/`: `server/auth/` provider, handlers, middleware, routes, settings; `server/mcpserver/server.py`; `server/lowlevel/server.py` `streamable_http_app`; `shared/auth.py`). A subtask that finds a mismatch stops and asks.
- Route order in `streamable_http_app` = SDK auth routes, `/mcp`, PRM, `custom_route` routes; first match wins.
- `build_metadata` hardcodes `client_secret_post` / `client_secret_basic` as token endpoint auth methods.
- AS `scopes_supported` = `ClientRegistrationOptions.valid_scopes`; PRM `scopes_supported` = `AuthSettings.required_scopes`.
- 401 `WWW-Authenticate: Bearer error="invalid_token", error_description, resource_metadata` — `resource_metadata` only with `resource_server_url` set.
- Non-empty `required_scopes` → 403 if any is missing (hence none set here).
- DCR without `token_endpoint_auth_method` → the SDK sets `client_secret_post` and generates a secret before `register_client`.
- `/authorize` checks `client.validate_scope` (client `scope` from `get_client`) before the provider → `invalid_scope`.
- `/token`, code grant: load → the SDK checks `client_id`, `expires_at` (against `time.time()`), `redirect_uri` (if given explicitly at authorize), PKCE S256 → exchange.
- `/token`, refresh grant: load → each requested scope must be in `RefreshToken.scopes` → `exchange_refresh_token(client, token, scopes)`.
- `resource` of `/token` never reaches the provider.
- `/revoke` calls `load_access_token`, then `load_refresh_token`; revokes only if `client_id` matches. Its form needs a `client_secret` field (`RevocationRequest`, no default), empty for a public client; without it → 400 `invalid_request`, nothing revoked (P13 2.5).
- A JSON body on `/token` → 401 `invalid_client` (form encoding only).
- `validate_issuer_url`: `http` only for localhost.
- `custom_route` has no body limit (Caddy limits it, «Caddy»).
- `AuthSettings` reads no env; the `mcp` server object is built at import.

## claude.ai as a client
- Callbacks `https://claude.ai/api/mcp/auth_callback` and `https://claude.com/api/mcp/auth_callback`.
- Requests scopes = PRM `scopes_supported` + `offline_access` if the AS lists it; PKCE S256.
- DCR on each new connection (CIMD only if the AS declares it; it does not); uses the first of `authorization_servers` only.
- PRM `resource` must equal the typed connector URL exactly.
- Discovery, DCR and `/token` come from Anthropic IPs, 10 s timeout (30 s for refresh); refresh on a 401 and 5 min before expiry; expects `invalid_grant` for a dead refresh token.
- All claude.ai clients are named «Claude».

## Tables
Migration `db/migrations/008_oauth.sql`, add-only (Hard rule 7). Column types not named below follow the schema conventions (timestamps `timestamptz`; `redirect_uri_provided_explicitly`, `ok` `boolean`; `count`, `fails` `int DEFAULT 0`; the rest `text`). All are `NOT NULL` except `csrf_hash`, `login_ok_at`, `used_at`, `grace_used_at`, `revoked_at`, `oauth_tokens.code_hash`, `users.reset_at`, `login_attempts.next_at`, `oauth_events.client_id`, `detail`, `ip` and the two `tool_calls` columns; the migration is the truth. Table details: `database.md` «OAuth (008)».
- `oauth_clients (client_id text PK, info jsonb NOT NULL, created_at)` — the SDK client info as stored after «Registration (DCR)».
- `oauth_authz_requests` (pending) — `tx_hash text PK`, `client_id` → `oauth_clients ON DELETE CASCADE`, `params jsonb` (`state`, `redirect_uri`, `redirect_uri_provided_explicitly`, `code_challenge`, `scopes`, `resource`), `csrf_hash`, `login_ok_at`, `subject` (009: who logged in, set with `login_ok_at`), `created_at`, `expires_at NOT NULL`. Consumed by `UPDATE … SET expires_at = now(), login_ok_at = NULL WHERE … expires_at > now() AND login_ok_at IS NOT NULL RETURNING` (no extra column): under READ COMMITTED a transaction that began before the winner committed re-checks the row with its own older `now()`, so only the cleared `login_ok_at` stops a second consume.
- `oauth_codes` — `code_hash PK`, `client_id` → cascade, `subject`, `scopes text[]`, `requested_scopes text[]`, `resource`, `code_challenge`, `redirect_uri`, `redirect_uri_provided_explicitly`, `created_at`, `expires_at`, `used_at`.
- `oauth_tokens` — `token_hash PK`, `kind CHECK IN ('access','refresh')`, `client_id` → cascade, `subject`, `scopes`, `requested_scopes`, `resource`, `family_id uuid`, `code_hash`, `created_at`, `expires_at`, `used_at`, `grace_used_at`, `revoked_at`; indexes on `family_id`, `code_hash`. Used refresh rows are kept until `expires_at` (replay detection).
- `users` — `id int` identity PK, `login text UNIQUE`, `reader_id` → `readers` `UNIQUE`, `password_hash`, `totp_secret bytea` (Fernet), `last_totp_step bigint DEFAULT 0`, `created_at`, `reset_at`.
- `login_attempts` — `key text PK` (`ip` or its `/64` for IPv6, or `'global'`), `window_start`, `count`, `fails`, `next_at`.
- `oauth_events` — `id bigserial` PK, `at`, `event`, `client_id` (no foreign key), `ok`, `detail`, `ip text`. Never a secret, code, token, `state` or invite hash in `detail`.
- `tool_calls` + `client_id text`, `subject text`, index `tool_calls_subject_at_idx (subject, at)` (the write-limit count; `tool_calls` retention stays A23); 009 + `writes int` (what the call counts against its limit, «Write limits»).
- Retention: expired OAuth rows (pending, codes, tokens), `login_attempts` and `oauth_events` are cleaned on each insert into that table — events older than `oauth_events_days` (30) or beyond `oauth_events_max` (50 000) rows go, IPs are kept ≤ 30 days, junk requests are not logged. These, the client eviction («Registration (DCR)») and `channels` `DROP_GROUPS` are the only deletions MCP makes.

## State keys
Defaults in `app/common/state.py` `DEFAULTS` (one concept line, a `database.md` row each). None holds a secret.

| Key | Default | Meaning |
| --- | --- | --- |
| `oauth_login_until` | null | login window end (UTC); `/login`, `/consent` live only before it |
| `oauth_login_open_min` | 10 | `ops/oauth.sh open` default minutes |
| `oauth_login_open_max_min` | 60 | `open` ceiling |
| `oauth_pending_max` | 3 | live pending rows at once |
| `oauth_pending_s` | 300 | pending lifetime |
| `oauth_code_s` | 60 | code lifetime |
| `oauth_access_s` | 3600 | access token lifetime |
| `oauth_refresh_days` | 30 | refresh lifetime (sliding with rotation) |
| `refresh_grace_s` | 10 | one reuse of a rotated refresh by the same client |
| `oauth_redirect_uris` | [`https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`] | allowed DCR redirect URIs |
| `oauth_clients_max` | 20 | registered clients; at the cap the oldest one not in use is evicted |
| `oauth_client_idle_s` | 3600 | life of a client not in use |
| `oauth_register_per_min` | 10 | registrations per minute, global |
| `oauth_events_days` | 30 | `oauth_events` age |
| `oauth_events_max` | 50000 | `oauth_events` rows |
| `login_ip_per_hour` | 10 | POST `/login` per IP key an hour |
| `login_per_hour` | 30 | POST `/login` in total an hour |
| `login_delay_s` | 2 | base delay after a failure |
| `login_delay_max_s` | 300 | delay ceiling |
| `legacy_enabled` | true | legacy secrets accepted |
| `legacy_until` | null | legacy accepted until this date (null = no end) |
| `write_limits` | `{"mark_read": 20, "remember": 30, "memory_rewrite": 60, "channels": 60}` | writes an hour per subject («Write limits») |

Code constants, not `state` (like `channels.TARGETS_MAX`): `client_name` ≤ 64, client `scope` string ≤ 512, logged auth-method value ≤ 40, TOTP and scrypt parameters.

## Scopes
- `tg:read` = `echo`, `guide`, `status`, `fetch_new`, `get_posts`, `channel_posts`, `search`, `memory_read`, `channels list`.
- `tg:write` = `mark_read`, `remember`, `memory_rewrite`, `channels add`, `pause`, `resume`, `set_side`.
- `tg:delete` = `channels archive`, `set_groups` (it may drop groups, `DROP_GROUPS`).
- `offline_access` is accepted and echoed in the granted scopes only when requested; never a checkbox; a refresh token is issued regardless (OAuth 2.1 public client with rotation).
- `scopes.needed(tool, action)`; a test checks every registered tool and every `channels.ACTIONS` entry has a scope.
- `require_scope`: no token (in-memory `Client(mcp)`) = allowed; over HTTP `RequireAuthMiddleware` guarantees a token. Checked in `logged` before the tool; `channels` checks after `action in ACTIONS`. Missing scope → answer line, `tool_calls.ok=false`, no exception: `ERROR insufficient_scope: <tool[ action]> needs <scope>. Tell the user to reconnect tg-reader and allow <scope>` (new code in `app/common/errors.py` `CODES` and the concept Errors list).
- Scopes are hygiene and a journal, not a security boundary: claude.ai requests all scopes and confirms per tool, and `channels` joins list / add / archive. No `required_scopes`, no `valid_scopes` in the SDK settings.

## Registration (DCR)
`Provider.register_client`, in this order (one transaction; a refusal is raised after it commits, so the event stays):
1. Exactly one redirect URI, `str(uri)` equal to one of `state.oauth_redirect_uris` → else `RegistrationError("invalid_redirect_uri")`, no event (junk).
2. `token_endpoint_auth_method` only `none` (the SDK would keep a `client_secret` in clear); anything else, incl. absent (the SDK turns it into `client_secret_post`) → `RegistrationError("invalid_client_metadata")` + an `oauth_events` row `event='register'`, `ok=false`, `detail='auth_method=<value ≤ 40 chars>'`. If claude.ai is refused live (step 8.2), encrypted client secrets are a separate task.
3. Stored `scope` = sent ∪ `tg:*` ∪ `offline_access` (sent order first; ≤ 512 chars, else `invalid_client_metadata`), so the SDK `validate_scope` at `/authorize` passes.
4. Limits (`invalid_client_metadata`, no event): `oauth_register_per_min` global (`store.recent_clients`), then `oauth_clients_max` (`store.add_client` False = full: evicts the oldest client not in use, never one in use); a client not in use lives `oauth_client_idle_s`. "In use" (`store.FREE` negated) = a live token (`expires_at > now()`, `revoked_at IS NULL`), a live pending request or an unused live code, so a login under way is never evicted. The clean, count, evict and insert run under a transaction advisory lock (`store.LOCK`): parallel registrations cannot pass the cap.
- `client_name` is cleaned, not refused (`provider.clean_name`): printable chars only (no control, format or bidi marks), no RTL letters, trimmed to 64; empty → none. `logo_uri`, `client_uri`, `jwks_uri` dropped. `client_info` is changed in place, so the `/register` answer is the stored record.
- No CIMD: the AS metadata does not declare it.

## Window
- `/login` and `/consent` answer 404 unless `state.oauth_login_until` > now. Opened by `ops/oauth.sh open [min]` (default `oauth_login_open_min`, ≤ `oauth_login_open_max_min`), closed by `close` and by a successful consent.
- Reason: Anthropic IPs are shared; any claude.ai user can register a client and send the owner an `/authorize` link.
- `store.login_open`, `open_login`, `close_login` work on `state.oauth_login_until`.
- No web session after consent: the next connection needs a new window.

## Authorize
`Provider.authorize(client, params)`, in this order:
1. Window closed → `AuthorizeError("access_denied")`, nothing written.
2. Resource compared like the SDK (`AnyHttpUrl`, trailing slash ignored, host case-insensitive): foreign → `invalid_target`; none → canonical `<MCP_PUBLIC_URL>/mcp`.
3. Live pending ≥ `oauth_pending_max` → `temporarily_unavailable`.
4. Scopes ∩ (`tg:*` ∪ `offline_access`), request order, no duplicates; no `scope` in the request (SDK `scopes` None) → `tg:*`. A scope outside the client's stored `scope` never gets here (SDK `invalid_scope`).
5. Pending row (`tx_hash` = `digest(tx)`, `tx` = `secrets.token_urlsafe(32)`, lives `oauth_pending_s`; `params` = the SDK `AuthorizationParams` as JSON: `state`, `scopes`, `code_challenge`, `redirect_uri`, `redirect_uri_provided_explicitly`, `resource` = canonical `<MCP_PUBLIC_URL>/mcp` whatever accepted form came), return `<MCP_PUBLIC_URL>/login?tx=<tx>`.
- Refusals write nothing (no `oauth_events` row) and reach the client as the SDK redirect to its callback with `error`, `error_description`, `state`. `AuthorizeError` is a frozen dataclass: raised inside `async with pool().connection()` it breaks the context manager's exit, so it is returned out of the block and raised after it.
- `redirect_uri` and `state` later come from the DB, never from the request. The resource is stored in pending, code and tokens; `validate_token_resource=True`.
- `/token` does not check `resource` (the SDK does not pass it); it is fixed here.

## Tokens
- Values `secrets.token_urlsafe(32)` (≥ 256 bit); the DB keeps only the sha256 hex (`store.digest`). TTLs by DB `now()`; SDK objects get `expires_at` = epoch read from the DB.
- subject = what `check_login` returned (`str(users.reader_id)`), kept on the pending row by `store.set_login_ok` and copied into the code and its tokens.
- Code: `oauth_code_s` (60 s), one-shot. `grant(conn, pending, scopes) -> redirect URL` writes it in the caller's transaction (`construct_redirect_uri` with `code`, `state` from the pending row); granted = the requested scopes (request order) found in `scopes`, plus `offline_access` when requested; `requested_scopes` = the requested list; subject = `pending["subject"]`. `load_authorization_code` of a used, expired or unknown code revokes the tokens with its `code_hash` and returns None — unknown too, because cleanup on the next `add_code` deletes an expired used row, so a replay after ~60 s still kills its tokens (a no-op for a code that issued none). `exchange_authorization_code` consumes atomically (`UPDATE … WHERE used_at IS NULL AND expires_at > now() RETURNING`; 0 rows → `TokenError("invalid_grant")`), so a wrong verifier (checked by the SDK before exchange) does not burn the code; new family; `OAuthToken.scope` = granted, `expires_in` = `oauth_access_s`.
- Access: `oauth_access_s` (1 h). Refresh: `oauth_refresh_days` (30 d) sliding with rotation, always issued.
- Refresh load: unused → returned; used within `refresh_grace_s` by the same client with grace unused → returned, and the exchange issues a new pair in the same family and sets `grace_used_at`; otherwise the family and its access tokens are revoked, None. Unknown, expired or revoked → None; the SDK answers every None `invalid_grant` ("refresh token does not exist"), as claude.ai expects. The exchange takes `store.rotate`, else `store.use_grace` (same client); neither (a lost race) → `TokenError("invalid_grant")`, nothing revoked.
- Refresh scopes: `RefreshToken.scopes` = requested ∪ granted (so the SDK check passes for the original list after a dropped `tg:delete`); the exchange grants requested-in-call ∩ granted (all granted if none sent: the SDK then passes `RefreshToken.scopes`), in granted order; the new pair stores that narrowed list and carries `requested_scopes` and `code_hash` on, so a narrowing is kept by later rotations.
- Side effects in `load_*` only revoke; issuing happens only in `exchange_*`.
- `load_access_token`: DB lookup every call (no cache): `store.get_token(…, "access")`; expired, revoked, unknown or a refresh value → None; `expires_at` = epoch from the DB.
- Revoke (`revoke_token`, after the SDK matched the client): the live row of the token (access or refresh, by its type) → `store.revoke_family`; nothing for legacy, a dead or an unknown token. An old refresh in `/revoke` revokes the family either way: inside grace it loads and `revoke_token` runs; outside grace `load_refresh_token` already revoked it.
- Store (`app/oauth/store.py`): pending `add_pending` (False = cap), `get_pending`, `set_csrf`, `set_login_ok`, `take_pending`, `consent_view`; codes `add_code`, `get_code`, `use_code`; tokens `add_pair` (family, `code_hash` carried on through rotations), `get_token` (+ `in_grace`), `rotate`, `use_grace`, `revoke_family`, `revoke_code`, `revoke_all`.
- Legacy: `config.LEGACY_DIGEST` (digest of `MCP_TOKEN`, ≥ 32 chars, else legacy off; the value is not kept) compared with `digest(token)` by `hmac.compare_digest` before the DB lookup; accepted while `state.legacy_enabled` and `state.legacy_until` is null or later than the DB `now()` (`::timestamptz`; an ISO UTC timestamp with offset, a date-only value would mean midnight in the DB session time zone); otherwise None (no fallback to the token table). Returns `AccessToken(client_id="legacy", subject="legacy", scopes=all three tg:*, resource=<MCP_PUBLIC_URL>/mcp, expires_at=None)` (`provider.LEGACY`).

## Secrets
- `OAUTH_KEY`: Fernet key (urlsafe base64 of 32 bytes, 44 chars; `openssl rand -base64 32 | tr '+/' '-_'`), in `.env` only. Read at start: format `^[A-Za-z0-9_-]{43}=$` and `Fernet()` ok → `config.fernet` (`load_fernet(env)`), else None and one warning line without the value (`OAUTH_KEY not set` / `OAUTH_KEY invalid`).
- No key → OAuth login off: `/login`, `/consent` 404, `user-create` refuses; `/mcp` with existing tokens, legacy and `/healthz` keep working.
- Key change = new key + `user-reset`; a new VPS: copy the key or `user-reset`. Dumps hold the Fernet-encrypted TOTP secret, never `OAUTH_KEY`.
- `restore.sh` on the live DB runs `after-restore` («ops»).
- Tokens, codes, `tx`, CSRF: only their sha256 in the DB. Passwords: scrypt. Nothing secret in `state`, logs, errors, `tool_calls`, `oauth_events`; foreign error text → class name only.

## Password, TOTP
- scrypt N=2^14, r=8, p=1, maxmem 64 MiB, 16-byte salt, 32-byte key; hash string `scrypt$N$r$p$<salt b64>$<key b64>`, checked with its own parameters (malformed → no match); run via `asyncio.to_thread` under `Semaphore(1)` (`mcp` `mem_limit` 256m). Limits are checked before hashing. A dummy hash (`DUMMY_HASH`, same cost, never matches) for an unknown login, same answer.
- TOTP (RFC 6238, stdlib `hmac`): SHA1, 30 s step, 6 digits, ±1 step, `compare_digest`; only 6 ASCII digits accepted; returns the matched step. Secret: 20 random bytes; `otpauth://totp/tg-reader:<login>?secret=<base32, no padding>&issuer=tg-reader&algorithm=SHA1&digits=6&period=30`; `users.totp_secret` = its Fernet token. Replay guard: `UPDATE users SET last_totp_step = :s WHERE … AND last_totp_step < :s` after a right password.
- Password from getpass on a tty (typed twice), else one stdin line; ≥ 16 chars (`app/cli/oauth.py` `PASSWORD_MIN`); never printed. The `otpauth://` URI and base32 secret are printed once, after the commit, and never stored in clear. `user-reset` keeps `last_totp_step` (it only grows).
- No hard lockout, no backup codes; `unlock` resets the limits, `open` does not.

## Login
- `count_attempt(conn, ip)` runs on every POST `/login` while the window is open, first after that check and before scrypt; False = refused, nothing counted. Keys: `ip_key(ip)` (IPv4 as is, IPv6 as its `/64`, IPv4-mapped IPv6 as the IPv4, not an IP → `unknown`) and `'global'`; hour windows; ceilings `login_ip_per_hour`, `login_per_hour`; a running `next_at` on either key refuses. An admitted attempt counts on both keys as a failure until `check_login` succeeds (so parallel attempts wait too, and a request that fails later, e.g. CSRF, is a failure): `fails` + 1, `next_at` = now + `login_delay_s`·2^(fails−1) ≤ `login_delay_max_s`. Both rows are locked (`FOR UPDATE`, key order) for the check. Cleanup on write: a row past its hour window with no running delay is deleted (count and fails restart).
- A stranger's failures can slow the owner (global key); `ops/oauth.sh unlock` resets.
- `check_login(conn, login, password, code, ip)`: password (unknown login → dummy hash), then TOTP, then the atomic `last_totp_step` update → subject (`str(users.reader_id)`) or None for any failure (a TOTP secret under another `OAUTH_KEY` too). Success resets `fails` and `next_at` of both keys of `ip`. The SQL of `users` and `login_attempts` lives in `login.py`, not `store.py`.
- Event `login` (`oauth_events`): one per POST `/login` that reached `check_login`, `ok` = success, `client_id` of the pending row, the IP; never the login name, password, code or CSRF. Refusals by limit, Origin, CSRF, a missing pending are junk: no event.
- Real client IP = `request.client.host` (Caddy overwrites `X-Forwarded-For`; uvicorn `proxy_headers`); never `X-Forwarded-*` directly.
- `user-reset` does not revoke tokens (the runbook runs `revoke-all`).

## Pages
- `pages.routes(provider)` → Starlette `Route`s over the provider's pool (`provider.pool`), mounted with `custom_route` (tests: `oauth_util.make_app`). Russian texts, English code. One inline `<style>` (`pages.STYLE`), its CSP hash computed at import; no scripts, no `style=` attributes.
- 404 when the window is closed, there is no `OAUTH_KEY` (`config.fernet` None, read per request), or no live pending; a 404 carries the same headers, sets no cookie, writes nothing.
- Headers on every page: `Referrer-Policy: same-origin` (not `no-referrer`: the POST would send `Origin: null`), CSP `default-src 'none'; style-src 'sha256-…'; frame-ancestors 'none'; base-uri 'none'` (no `form-action`: Chrome applies it to the redirect after a POST), `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`. Output via `html.escape(quote=True)`. Redirects are 303. Absolute URLs only from `MCP_PUBLIC_URL`.
- Cookie `__Host-tgr_tx` = the `tx` (`Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`); CSRF bound to the pending row (`csrf_hash`, set by GET `/login`).
- POST needs `Origin == MCP_PUBLIC_URL` and `Sec-Fetch-Site: same-origin` if the header is present.
- GET `/login?tx=…`: sets the cookie (a session cookie), a new CSRF (`secrets.token_urlsafe(32)`: the value in a hidden form field, only its digest via `store.set_csrf`), renders the form (fields `login`, `password`, `code`, `csrf`; relative `action="/login"`).
- POST `/login`: window closed → 404, nothing counted (a stranger cannot use up the owner's attempts while it is closed) → `count_attempt` (its own transaction, committed before scrypt) → Origin / `Sec-Fetch-Site` → cookie → window, live pending (else 404) → CSRF → `check_login` → `login_ok_at` + `subject`, 303 to relative `/consent`. One generic error for any other failure (`pages.login_failed()`, 400, «Вход не удался»: back, retry with a new code). No key → 404 before `count_attempt`.
- GET `/consent` (cookie `tx`; needs a live row with `login_ok_at`, else 404; one query `store.consent_view` with ages by the DB `now()`): the escaped client name (none → «без имени»), last 6 chars of `client_id`, client age and pending age as plain «N мин M с» (no absolute time), «Вы добавляете коннектор прямо сейчас?», a checkbox per requested `tg:*` in request order (`tg:delete` unchecked; `offline_access` has no box; a request without `scope` already holds all three, «Authorize»); never `logo_uri` / `client_uri`. It rotates the CSRF: a new value in the form, its digest replaces the login one (`store.set_csrf`; only a digest is stored, so the login value cannot be shown again, and the login form's CSRF no longer passes). Buttons `action=allow` «Разрешить», `action=deny` «Отмена».
- POST `/consent` (one transaction): no key → 404; Origin / `Sec-Fetch-Site` as POST `/login` → `pages.consent_failed()` (400 «Подтверждение не удалось», nothing consumed); no cookie, window closed, no live row with `login_ok_at` → 404; `digest(csrf)` ≠ `csrf_hash` → `consent_failed()`; then `store.take_pending` (lost race → 404). `allow` with at least one requested `tg:*` checked: `provider.grant` with the checked boxes ∩ `tg:*` ∩ requested, `store.close_login`, 303 to the callback with `code` and `state`; `deny`, or `allow` with no such box checked: 303 to the callback with `error=access_denied` and `state`, the window stays open. `redirect_uri`, `state` come from the row only (SDK `construct_redirect_uri`). A second POST → 404. No `oauth_events` row. The token answer names the granted scopes.

## Metadata
- Own routes inserted by `build_app` at `routes[0]` (first match wins, so they shadow the SDK ones): `/.well-known/oauth-authorization-server` = SDK `build_metadata` with overrides: `token_endpoint_auth_methods_supported` and `revocation_endpoint_auth_methods_supported` `["none"]` (the SDK lists `client_secret_post` / `_basic`; DCR accepts only public clients), `scopes_supported` `tg:*` + `offline_access`, `code_challenge_methods_supported` `["S256"]`, no CIMD; `/.well-known/oauth-protected-resource/mcp` = `resource` exactly `<MCP_PUBLIC_URL>/mcp`, `scopes_supported` `tg:*`, `authorization_servers` `[issuer]`. The issuer equals `MCP_PUBLIC_URL` with no trailing slash in both documents: the builders validate URL strings (a bare `AnyHttpUrl("https://host")` gains a `/`; `AuthSettings` keeps the string form, `url_preserve_empty_path`).
- Plain JSON (SDK handlers, `Cache-Control: public, max-age=3600`), GET only, no CORS (claude.ai fetches them server-side). Fixed by snapshot tests (`oauth_as_metadata`, `oauth_prm`).

## Server wiring
- `AuthSettings(issuer_url=MCP_PUBLIC_URL, resource_server_url=<MCP_PUBLIC_URL>/mcp, validate_token_resource=True, client_registration_options=ClientRegistrationOptions(enabled=True, default_scopes=[tg:read, tg:write, tg:delete, offline_access]), revocation_options=RevocationOptions(enabled=True))`; only `auth_server_provider=Provider(pool)` is passed (`server.PROVIDER`, `server.AUTH`, both built at import).
- `pages.routes(PROVIDER)` are added with `mcp.custom_route` (public, like `/healthz`). `build_app` raises `RuntimeError` unless the `/mcp` route is the SDK `RequireAuthMiddleware`, then puts `metadata.routes()` at `routes[0]`. `/mcp` without a valid token (unknown, expired, revoked, another `resource`, legacy off) → 401 with `resource_metadata=`. An `OPTIONS` on a metadata path falls through to the SDK route (CORS preflight).
- Tests: `tests/test_mcp_http.py` (fixture `client` sends a minted token; `app_client` none).
- Identity: `calllog._insert` writes `client_id`, `subject` from `get_access_token()` (NULL in-memory).

## Write limits
- Defaults in `state.write_limits` (table above): calls an hour per subject. Checked in `logged` after the scope check.
- used = the sum of `tool_calls.writes` in the last hour by `subject` (index `tool_calls_subject_at_idx`). `logged` stores `writes` = `calllog._writes` (reads 0, `channels add` the number of its `targets`, any other write 1) unless the answer is a whole-call `ERROR` (refusals by scope or limit, `bad_args`, …: 0); a batch with some item errors (`ok=false`) counts, as its other items were written. Rows logged before 009 have `writes` NULL and count nothing. used + this call > max → `ERROR limit: <tool[ action]> allows <max> writes an hour, <used> used. Wait and retry later` (existing code `limit`), `ok=false`.
- Sized so that scenario 4 (`add` of 30) and `remember` of 50 items per call pass.
- Legacy calls count under subject `legacy`. Calls without a token (the in-memory `Client(mcp)`, subject NULL) are not limited, as they pass `require_scope`. Reads (`channels list` included) and a `channels` action the token lacks the scope of (the tool answers `insufficient_scope`) are not checked. The check takes a transaction advisory lock per subject (`calllog.LOCK`) held until the call's row commits, so parallel writes of one subject are counted one by one. Code: `app/mcp/calllog.py` `_over`, `_writes`, SQL `USED` (`mcp-tools.md` «Call log»).

## Caddy
Routes of the `Caddyfile`; details and order: `deploy.md` «Access to MCP», «Logs».
- From `ALLOWED_IPS`: `/mcp` (always proxied: the app answers 401), `/token`, `/register`, `/revoke`, exact `/.well-known/oauth-authorization-server` and `/.well-known/oauth-protected-resource/mcp`.
- Path secret `/<MCP_PATH_SECRET>/mcp` (from `ALLOWED_IPS`) → `uri strip_prefix` + `header_up Authorization "Bearer {$MCP_TOKEN}"` (a client value is replaced).
- Public (any IP; the browser): `/authorize`, `/login`, `/consent`, with `request_body max_size 8KB`.
- Everything else: empty 404. HSTS header.
- Log filters in both the `default` and the site log delete `request>uri`, `request>headers>Authorization`, `Referer`, `Cookie`, `resp_headers>Location`, `Set-Cookie` (no `code=`, `state=`, cookie or token in logs).
- Port 8000 `expose` only; `MCP_TOKEN` in `mcp` and `caddy` env only.
- Smoke (`ci/smoke.sh`): `/mcp` without a token → 401 + `resource_metadata=`; PRM and AS metadata 200 allowed / 404 blocked; `/authorize` reachable from a blocked IP; `/login` 404 when closed; path secret with `Bearer evil` → 200; POST `/login` with `X-Forwarded-For: 1.2.3.4` leaves no `1.2.3.4` in `login_attempts`; logs lack `code=`, `state=`, secrets, `OAUTH_KEY`.

## Env
| Name | Used by | Note |
| --- | --- | --- |
| `MCP_PUBLIC_URL` | mcp | `https://${MCP_DOMAIN:-localhost}` in compose; default `https://localhost`, no trailing slash; issuer = it, resource = `<it>/mcp` |
| `OAUTH_KEY` | mcp | Fernet key, «Secrets»; `ops/deploy.sh` refuses a `.env` without a valid one (`^[A-Za-z0-9_-]{43}=$`); smoke generates one |
| `MCP_TOKEN` | mcp, caddy | legacy Bearer (app check) and the path-secret `header_up` |

Not in `collector`, `dev` or healthcheck env. `.env.example` lists the names.

## ops
`ops/oauth.sh` wraps `docker compose exec mcp python -m app.cli.oauth …` (as `ops/memory.sh`): `user-create`, `user-reset` with a tty (getpass), the rest with `exec -T`.
- `user-create <login>` (login `[A-Za-z0-9_.-]{1,64}`), `user-reset` — the user of reader 1 (`status.READER`); password (getpass on a tty, typed twice, else one stdin line, ≥ 16 chars), refused without `OAUTH_KEY` before the password is read; prints the `otpauth://` URI and base32 once; `user-create` refuses if reader 1 or the login has a user, `user-reset` if it has none; `user-reset` sets `reset_at`, does not revoke tokens.
- `open [min]` (default `oauth_login_open_min`, 1..`oauth_login_open_max_min`, else refused; prints the end in `state.timezone`), `close`, `unlock` (deletes every `login_attempts` row).
- `clients`, `tokens` (8-char hash prefixes only, cut in SQL), `events` (recent rows, failed events in 24 h by `event`, login failures from `login_attempts` keys with `fails > 0` (event `login` rows count only attempts that reached the password check), DCR refusals by auth method); each list ≤ `ROWS` (50) rows, times in `state.timezone`.
- `revoke-all` — tokens, codes, pending.
- `after-restore` — `revoke-all`, `close`, prints the legacy state and the last `users.reset_at`; run by `ops/restore.sh` on the live DB after a healthy start.
- `legacy on|off|until <YYYY-MM-DD>` — writes both `state.legacy_enabled` and `legacy_until`: `on` = (true, null: no end), `off` = (false, null), `until D` = (true, the start of day D in `state.timezone`, Asia/Tbilisi, stored as an ISO UTC timestamp with offset, e.g. `2099-01-15` → `2099-01-14T20:00:00+00:00`); legacy works through the day before D. A date not in the future is refused (use `off`); a time `YYYY-MM-DD HH:MM` is accepted too (`dates.parse_local`).
- `ops/rotate-secret.sh token` recreates `mcp caddy` (`--force-recreate`; both read `MCP_TOKEN`); its texts name legacy vs the OAuth connector.
- No output of hashes (beyond prefixes) or secrets other than the one-time TOTP print.

## Incident runbook
1. `ops/oauth.sh close`
2. `ops/oauth.sh revoke-all`
3. `ops/oauth.sh user-reset` (new password and TOTP)
4. `ops/rotate-secret.sh path` and `ops/rotate-secret.sh token`
5. Read `oauth_events` and `tool_calls` by `subject`, `client_id`.

## Threats
| Threat | Guard |
| --- | --- |
| Phishing `/authorize` link from another claude.ai user (shared IPs, open DCR) | login window, consent shows client age, pending age, `client_id` tail |
| Password guessing | window, per-IP and global limits with delays, TOTP with replay guard |
| Stolen access token | 1 h life, revoke (family) |
| Stolen refresh token | rotation; replay outside the grace kills the family |
| Dump leak | token / code hashes only, scrypt password, TOTP Fernet-encrypted, key not in dumps |
| Legacy secret leak | kill switch (`legacy off` / `until`), rotation; removed in P14 |
| Secrets in logs | Caddy log filters, no app access log, no secret in `oauth_events` / `tool_calls` |
