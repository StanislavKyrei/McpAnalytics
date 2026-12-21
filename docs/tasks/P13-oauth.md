# P13 — OAuth 2.1 authorization of the MCP server
Branch: task/P13-oauth

## Goal
An own OAuth 2.1 authorization server in the `mcp` service (SDK `mcp` 2.3.0 `auth_server_provider`)
for the claude.ai connector (web, Desktop, phone): DCR, authorize with a one-shot login window,
password + TOTP, consent, PKCE S256 codes, rotating refresh tokens, revocation, scopes per tool,
write limits, caller identity in `tool_calls`. The legacy secrets (path, `MCP_TOKEN`) keep working
through the app (P14 removes them). Closes A18.

## Context
Root `AGENTS.md` Hard rules 2, 4, 5, 8, 10, 12, invariants; `docs/concept.md` «Decisions» (Access, MCP),
«MCP server» → «General rules», «Database» → «`state` keys», «Access, security, deployment»;
`docs/architecture/` `deploy.md`, `database.md`, `mcp-tools.md`, new `oauth.md`; `docs/RECIPES.md` 1–4, 8.
Key files: `app/mcp/server.py` (`build_app`, `custom_route`), `app/mcp/calllog.py` (`logged`, `_insert`),
`app/mcp/tools/channels.py` (`ACTIONS`, `DROP_GROUPS`), `app/common/state.py`, `app/common/errors.py`,
`Caddyfile`, `docker-compose.yml`, `ci/smoke.sh`, `ops/deploy.sh`, `ops/restore.sh`, `ops/rotate-secret.sh`.
SDK (dev image `/opt/venv/lib/python3.13/site-packages/mcp/`): `server/auth/` (provider, handlers,
middleware, routes, settings), `server/mcpserver/server.py`, `server/lowlevel/server.py`
`streamable_http_app`, `shared/auth.py`. The full design is Appendix A; from 1.1 on it lives in
`docs/architecture/oauth.md`, which every later subtask reads instead of this appendix.

## Shared decisions
- Package `app/oauth/`: `config.py` (env: `MCP_PUBLIC_URL`, issuer, resource, legacy digest, Fernet),
  `scopes.py` (tool → scope map, `require_scope`), `store.py` (all OAuth SQL, cleanup, events, window),
  `provider.py` (`Provider`, SDK provider protocol + `grant`), `secret.py` (scrypt, TOTP, Fernet),
  `login.py` (users check, `login_attempts`), `pages.py` (`/login`, `/consent` routes),
  `metadata.py` (AS metadata + PRM routes). CLI `app/cli/oauth.py`, wrapper `ops/oauth.sh`.
- Scopes `tg:read`, `tg:write`, `tg:delete` (+ `offline_access`, never a checkbox). Map: A.6.
- New error code `insufficient_scope`: `ERROR insufficient_scope: <tool[ action]> needs <scope>. Tell
  the user to reconnect tg-reader and allow <scope>`. Write limit: existing code `limit`:
  `ERROR limit: <tool[ action]> allows <max> writes an hour, <used> used. Wait and retry later`.
- subject = `str(readers.id)` = `"1"`; legacy `AccessToken(client_id="legacy", subject="legacy", scopes
  = all three, resource=<MCP_PUBLIC_URL>/mcp, expires_at=None)`.
- Tokens: `secrets.token_urlsafe(32)` (≥ 256 bit); DB keeps only `sha256` hex (`store.digest`); TTLs by DB
  `now()`; SDK objects get `expires_at` = epoch read from the DB.
- Migration `db/migrations/008_oauth.sql` (DDL in A.10, add-only). State keys: A.11 (one concept line).
- `Provider(pool)` takes a pool getter (`app.mcp.server.pool` in prod, a fixture pool in tests); every
  method runs in `async with pool().connection()`.
- Test helper `tests/oauth_util.py`: `make_app(pool)` = Starlette(SDK `create_auth_routes(provider, …)`
  + `pages.routes(provider)`), `pkce()`, `register(client)`, `mint_token(url, scopes, …)`;
  TestClient `base_url="https://localhost"`; `MCP_PUBLIC_URL` default `https://localhost`.
- Test files: `test_oauth_store.py`, `test_oauth_provider.py` (DCR, authorize), `test_oauth_tokens.py`
  (code, refresh, access, revoke), `test_oauth_secret.py`, `test_oauth_login.py`, `test_cli_oauth.py`,
  `test_oauth_pages.py`, `test_oauth_flow.py`, `test_oauth_metadata.py`; `test_mcp_http.py` grows.
- Pages: Russian texts, English code; headers, cookie, CSRF, Origin rules: A.9. Window: A.3.
- Caddy routes: A.12. ops commands: A.13. Docs go in the same subtask as the contract (Workflow 3).

## Assumptions
- `cryptography==50.0.2` becomes a direct dependency (already in `uv.lock` via `pyjwt[crypto]`); Hard rule 10
  allows it by this line; `docs/audit/licenses.md` gets a row. `python-multipart` is already locked via `mcp`.
- Scopes are hygiene and a journal, not a security boundary: claude.ai requests all scopes and confirms
  per tool, and `channels` joins list/add/archive. Splitting `channels` into read/admin is a future task.
- `write_limits` defaults `{"mark_read": 20, "remember": 30, "memory_rewrite": 60, "channels": 60}` calls
  an hour per subject (`ok=true` rows of `tool_calls`); `channels` counts write actions only, `add` by
  number of targets: scenario 4 (`add` of 30) and `remember` of 50 items per call pass.
- `/token` does not check `resource`: the SDK does not pass it to the provider; it is fixed at `/authorize`.
- DCR accepts only `token_endpoint_auth_method="none"` (the SDK would keep a `client_secret` in clear). If
  claude.ai is refused (`oauth_events`, step 8.2), encrypted client secrets are a separate task.
- No CIMD: the AS metadata does not declare it, claude.ai uses DCR.
- Dumps hold the Fernet-encrypted TOTP secret, never `OAUTH_KEY`.
- A refresh token is always issued (OAuth 2.1 public client with rotation); `offline_access` is only
  echoed in the granted scopes when requested.
- Input bounds (`client_name` 64, client `scope` string 512, logged auth-method value 40) and the TOTP /
  scrypt constants are code constants (like `channels.TARGETS_MAX`), not `state` keys.
- The pending row is consumed by `UPDATE … SET expires_at = now() … RETURNING` (no extra column); the
  cookie value is the `tx`; `csrf_hash` is set by GET `/login`.
- Login delay applies to the ip/64 key and the global key; a stranger's failures can slow the owner;
  `ops/oauth.sh unlock` resets. `user-reset` does not revoke tokens (the runbook runs `revoke-all`).
- After 5.1 `ops/deploy.sh` refuses a `.env` without a valid `OAUTH_KEY` (step 8.1 adds it first).
- Metadata routes answer plain JSON without CORS (claude.ai fetches them server-side).
- `tool_calls (subject, at)` index for the limit count (recipe 8); `tool_calls` retention stays A23.
- SDK facts (A.1) were verified by the author on 2.3.0; a subtask that finds a mismatch stops and asks.

## Don't
- Remove legacy access (path secret, `MCP_TOKEN`): P14. No CIMD, no encrypted client secrets, no web
  session after consent, no backup codes, no `channels` split, no `required_scopes`, no
  `valid_scopes`, no entrypoint for `mcp`, no DNS-rebinding check in the app, no other new dependency.
- No LLM, no model keys; no secret in `state`, logs, errors, `tool_calls` or `oauth_events`.
- Never build absolute URLs from `Host` / `X-Forwarded-*`; never render or fetch `logo_uri`,
  `client_uri`, `jwks_uri`. Do not touch P12 code.

## Item 1. Design docs, schema, state keys, storage
Result: `oauth.md` holds the design, migration 008 and the state keys exist, `app/oauth/store.py`
and `scopes.py` work on a real DB; the server is unchanged | Item check: full suite, lint,
`bash ci/static.sh origin/main` green; migrations apply on a clean DB (suite template).

- [x] 1.1 `docs/architecture/oauth.md` from Appendix A
  Files: docs/architecture/oauth.md, docs/architecture/README.md | Do: English topic: purpose, flows
  (DCR → authorize → login → consent → token → `/mcp` → refresh → revoke), SDK facts, DDL (A.10), state
  keys (A.11), scope map (A.6), Caddy route map (A.12), ops commands (A.13), incident runbook (A.14),
  threats (A.15); index line in README | Sample: `docs/architecture/deploy.md` layout | Recipe: none
  Read: this plan «Appendix A», docs/architecture/README.md, deploy.md head
  Done when: `bash ci/static.sh origin/main` green | Docs: these
- [x] 1.2 Concept and root rules
  Files: docs/concept.md, AGENTS.md | Do: concept «Decisions» rows Access and MCP; «Access, security,
  deployment» → «MCP access»: OAuth (point 5 `fastmcp` replaced), legacy kept until P14, login window,
  threats table rows (A.15), a link to `oauth.md`; root Hard rule 4 (the only MCP deletions: `DROP_GROUPS`
  and expired OAuth rows), Hard rule 10 (`cryptography` direct), Stack line | Sample: none | Recipe: none
  Read: docs/concept.md 1-30 and 636-690, AGENTS.md, docs/architecture/oauth.md
  Done when: `pytest -q tests/test_schema.py tests/test_mcp_server.py` green | Docs: these
- [x] 1.3 Migration 008 and schema tests
  Files: db/migrations/008_oauth.sql, tests/test_schema.py, docs/architecture/database.md,
  db/migrations/AGENTS.md | Do: DDL of A.10 exactly (add-only, incl. `tool_calls.client_id`, `subject`,
  index); tests for each CHECK, PK and FK cascade | Sample: `test_cards_checks_unique_and_history`
  Recipe: 1, 8 | Read: db/migrations/AGENTS.md, 001_init.sql `tool_calls`, oauth.md «Tables»
  Done when: `pytest -q tests/test_schema.py tests/test_migrate.py` green | Docs: database.md «Tables»
- [x] 1.4 OAuth `state` keys
  Files: app/common/state.py, docs/concept.md, docs/architecture/database.md, tests/test_schema.py
  Do: A.11 keys in `DEFAULTS` and in the one concept line; a `database.md` row each (who reads/writes)
  Sample: `test_state_defaults_and_set` | Recipe: 2 | Read: oauth.md «State keys», state.py
  Done when: `pytest -q tests/test_schema.py` green | Docs: database.md «`state` keys»
- [x] 1.5 `app/oauth/store.py`: digest, events, clients, window, cleanup
  Files: app/oauth/__init__.py, app/oauth/store.py, app/oauth/AGENTS.md, tests/test_oauth_store.py,
  AGENTS.md (Map) | Do: `digest()`; `event(conn, event, client_id, ok, detail, ip)` with cleanup on each
  write (A.10 retention); clients insert with eviction (oldest without tokens, idle `oauth_client_idle_s`,
  max `oauth_clients_max`), get, count of registrations per minute; `login_open`, `open_login`,
  `close_login` on `state.oauth_login_until` | Sample: `app/common/targets.py` `add_target` + its tests in
  `tests/test_import_channels.py` | Recipe: 1 (SQL constants) | Read: oauth.md, tests/AGENTS.md
  Done when: `pytest -q tests/test_oauth_store.py` green, lint green | Docs: app/oauth/AGENTS.md, Map
- [x] 1.6 `store.py`: pending, codes, tokens
  Files: app/oauth/store.py, tests/test_oauth_store.py | Do: pending insert (cap `oauth_pending_max`
  live), find by tx, set csrf / `login_ok_at`, atomic consume; code insert / find / consume
  (`UPDATE … WHERE used_at IS NULL AND expires_at > now() RETURNING`); token pair insert with family,
  find by hash, rotate (`used_at`), grace mark, revoke family / by code / all; expired-row cleanup on each
  write | Sample: 1.5 | Recipe: 1 | Read: oauth.md «Tables», «Tokens»
  Done when: `pytest -q tests/test_oauth_store.py` green | Docs: app/oauth/AGENTS.md
- [x] 1.7 `app/oauth/scopes.py`
  Files: app/oauth/scopes.py, tests/test_oauth_scopes.py (row in tests/AGENTS.md) | Do: constants, map
  A.6, `needed(tool, action)`; a test that every registered tool and every `channels.ACTIONS` entry has
  a scope | Sample: none | Recipe: none | Read: oauth.md «Scopes», app/mcp/server.py
  Done when: test green, lint green | Docs: app/oauth/AGENTS.md

## Item 2. Provider: DCR, authorize, codes, refresh, access, revoke
Result: `Provider` implements the SDK protocol on the DB, tested directly and over
`tests/oauth_util.py` `make_app` (SDK auth routes); the server is unchanged | Item check: full suite, lint.

- [x] 2.1 `config.py`, `Provider` skeleton, DCR
  Files: app/oauth/config.py, app/oauth/provider.py, tests/oauth_util.py, tests/test_oauth_provider.py
  Do: `MCP_PUBLIC_URL` (default `https://localhost`, no trailing slash), issuer, resource, `same_resource`
  (SDK-style `AnyHttpUrl`, trailing slash ignored); `get_client`, `register_client` per A.8 (one exact
  redirect URI from `state.oauth_redirect_uris`, auth method `none` only + event, scope union, name
  sanitize, drop URIs, limits) | Sample: none | Recipe: none
  Read: SDK `server/auth/provider.py`, `handlers/register.py`, `routes.py`, `shared/auth.py`; oauth.md
  Done when: `pytest -q tests/test_oauth_provider.py` green (foreign URI, claude.com URI, no auth method
  → refused + event, overflow) | Docs: oauth.md if code differs
- [x] 2.2 `authorize()`
  Files: app/oauth/provider.py, app/oauth/store.py, tests/test_oauth_provider.py | Do: A.3 order: window
  closed → `AuthorizeError("access_denied")`, nothing written; foreign resource → `invalid_target`, none →
  canonical; pending cap → `temporarily_unavailable`; scopes ∩ (`tg:*` ∪ `offline_access`); pending row;
  return `<MCP_PUBLIC_URL>/login?tx=<tx>` | Sample: 2.1 | Recipe: none
  Read: SDK `handlers/authorize.py`; oauth.md «Authorize» | Done when: tests (closed window redirect, no
  row; cap; resource slash / upper-case host accepted) green | Docs: oauth.md
- [x] 2.3 Codes: `grant`, load, exchange
  Files: app/oauth/provider.py, tests/test_oauth_tokens.py | Do: `grant(conn, pending, scopes) -> redirect
  URL` (code 60 s, `construct_redirect_uri`); `load_authorization_code` (replay → revoke tokens by code,
  None); `exchange_authorization_code` (atomic consume or `TokenError("invalid_grant")`, new family,
  `OAuthToken.scope` = granted) | Sample: 2.1 | Recipe: none
  Read: SDK `handlers/token.py`, `provider.py`; oauth.md «Tokens»
  Done when: tests over `make_app` `/token` (bad verifier keeps the code, replay kills tokens, JSON body →
  401 `invalid_client`) green | Docs: oauth.md
- [x] 2.4 Refresh with grace
  Files: app/oauth/provider.py, tests/test_oauth_tokens.py | Do: A.7 refresh rules (scopes = requested ∪
  granted on load, ∩ on exchange; rotation; one grace within `refresh_grace_s`, same client; else family
  revoked) | Sample: 2.3 | Recipe: none | Read: oauth.md «Tokens», SDK `handlers/token.py`
  Done when: tests (inside / outside grace, second grace kills family, full original scope list after a
  dropped `tg:delete`) green | Docs: oauth.md
- [x] 2.5 Access tokens, legacy, revoke
  Files: app/oauth/config.py, app/oauth/provider.py, tests/test_oauth_tokens.py | Do: legacy digest from
  `MCP_TOKEN` (≥ 32 chars else off) compared by `hmac.compare_digest`, `state.legacy_enabled` /
  `legacy_until`; DB lookup every call (no cache); `revoke_token` revokes the family, nothing for legacy
  Sample: 2.3 | Recipe: none | Read: SDK `handlers/revoke.py`, `middleware/bearer_auth.py`; oauth.md
  Done when: tests (expired, revoked, legacy on/off/after date, `/revoke` with an old refresh kills the
  family) green | Docs: oauth.md, app/oauth/AGENTS.md

## Item 3. Password, TOTP, secret key, login limits, CLI, ops
Result: an owner can be created and checked; the window and legacy switches work from `ops/oauth.sh`
| Item check: full suite, lint, `bash ci/static.sh origin/main` green; dev image rebuilt.

- [x] 3.1 `cryptography` dependency
  Files: pyproject.toml, uv.lock, docs/audit/licenses.md | Do: `cryptography==50.0.2` in `dependencies`,
  `uv lock` in dev (lock unchanged but the root entry), licence row from installed metadata; rebuild dev
  and mcp | Sample: none | Recipe: none | Read: docs/audit/licenses.md «Adding or bumping»
  Done when: `docker compose exec -T dev python -c "import cryptography"` ok, full suite green | Docs: licenses.md
- [x] 3.2 Fernet key in `config.py`
  Files: app/oauth/config.py, tests/test_oauth_secret.py | Do: `OAUTH_KEY` read at start, format
  `^[A-Za-z0-9_-]{43}=$` + `Fernet()` ok → `fernet`, else None and one log line without the value
  Sample: 2.5 legacy loading | Recipe: none | Read: oauth.md «Secrets»
  Done when: tests (missing, bad, good key; value never in caplog) green | Docs: oauth.md
- [x] 3.3 `secret.py`: scrypt and TOTP
  Files: app/oauth/secret.py, tests/test_oauth_secret.py | Do: `hash_password` / `check_password`
  (scrypt N=2^14 r=8 p=1 maxmem 64 MiB, params in the string, `to_thread` under `Semaphore(1)`, dummy hash
  for unknown login); TOTP RFC 6238 (30 s, 6 digits, ±1, `compare_digest`, returns the matched step),
  `otpauth://` URI, Fernet encrypt / decrypt | Sample: none | Recipe: none | Read: oauth.md «Password, TOTP»
  Done when: RFC 6238 SHA1 vectors (6-digit truncation) and hash round trip green | Docs: oauth.md
- [x] 3.4 `login.py`: users check and `login_attempts`
  Files: app/oauth/login.py, tests/test_oauth_login.py | Do: `count_attempt(conn, ip)` first (ip/64 for
  IPv6, keys ip and `global`, hour windows, delay `login_delay_s`·2^(fails−1) ≤ `login_delay_max_s`,
  ceilings `login_ip_per_hour`, `login_per_hour`; cleanup on write); `check_login(conn, login, password,
  code)` (password, then atomic `last_totp_step` update) → subject or None; success resets fails
  Sample: 1.5 store tests | Recipe: none | Read: oauth.md «Login»
  Done when: tests (wrong TOTP, TOTP step replay, limit refuses before scrypt — scrypt monkeypatched to
  fail if called) green | Docs: oauth.md
- [x] 3.5 `app/cli/oauth.py`: user and switches
  Files: app/cli/oauth.py, tests/test_cli_oauth.py | Do: `user-create`, `user-reset` (password from
  getpass on a tty, else one stdin line; ≥ 16 chars; refused without key; prints `otpauth://` and base32
  once), `open [min]` (default `oauth_login_open_min`, ≤ `oauth_login_open_max_min`), `close`, `unlock`,
  `legacy on|off|until <YYYY-MM-DD>` | Sample: `app/cli/memory.py` + `tests/test_cli_memory.py`
  `test_main_prints_class_name_only` | Recipe: none | Read: app/cli/AGENTS.md, oauth.md «ops»
  Done when: `pytest -q tests/test_cli_oauth.py` green | Docs: app/cli/AGENTS.md
- [x] 3.6 `app/cli/oauth.py`: reports and restore
  Files: app/cli/oauth.py, tests/test_cli_oauth.py | Do: `clients`, `tokens` (8-char hash prefixes),
  `revoke-all` (tokens, codes, pending), `after-restore` (revoke-all, close, print legacy state and last
  `users.reset_at`), `events` (recent rows, login failures in 24 h, DCR refusals) | Sample: 3.5
  Recipe: none | Read: oauth.md «ops» | Done when: tests green, no hash or secret in output | Docs: app/cli/AGENTS.md
- [x] 3.7 `ops/oauth.sh`
  Files: ops/oauth.sh, ops/AGENTS.md, docs/architecture/deploy.md | Do: wrapper as `ops/memory.sh`;
  `user-create` / `user-reset` via `docker compose exec mcp` (tty for getpass), others `exec -T`
  Sample: ops/memory.sh | Recipe: none | Read: ops/AGENTS.md, ops/memory.sh
  Done when: `bash ci/static.sh origin/main` green | Docs: ops/AGENTS.md, deploy.md

## Item 4. `/login` and `/consent`, full cycle
Result: the pages work in the test app; the whole OAuth flow passes in pytest; the server is unchanged
| Item check: full suite, lint.

- [x] 4.1 Page frame and GET `/login`
  Files: app/oauth/pages.py, tests/test_oauth_pages.py, tests/oauth_util.py | Do: `routes(provider)`;
  one inline `<style>`, CSP hash at import; headers A.9; 404 when window closed, no key or no live pending;
  GET `/login?tx` sets cookie `__Host-tgr_tx` = tx, new CSRF hash, renders form (`html.escape(quote=True)`)
  Sample: `server.healthz` | Recipe: none | Read: oauth.md «Pages», SDK `server/mcpserver/server.py`
  `custom_route` | Done when: tests (headers, `Referrer-Policy: same-origin`, 404 cases) green | Docs: oauth.md
- [x] 4.2 POST `/login`
  Files: app/oauth/pages.py, tests/test_oauth_pages.py | Do: `count_attempt` first; Origin ==
  `MCP_PUBLIC_URL`, `Sec-Fetch-Site` same-origin if sent; cookie → pending; CSRF; `check_login`;
  `login_ok_at`, 303 `/consent`; one generic error | Sample: 4.1 | Recipe: none | Read: oauth.md «Pages»
  Done when: tests (`Origin: null` refused, wrong TOTP, limit) green | Docs: none
- [x] 4.3 GET / POST `/consent`
  Files: app/oauth/pages.py, tests/test_oauth_pages.py | Do: show client age, pending age, last 6 of
  `client_id`, «Вы добавляете коннектор прямо сейчас?», checkboxes of requested `tg:*` (all three if none;
  `tg:delete` unchecked); POST: consume pending atomically, `provider.grant`, close the window, 303 to
  callback with `code`, `state` from the DB; «Отмена» → `access_denied` | Sample: 4.2 | Recipe: none
  Read: oauth.md «Pages», «Window» | Done when: tests (consent closes window, second POST 404) green | Docs: oauth.md
- [x] 4.4 Full-cycle test
  Files: tests/test_oauth_flow.py, tests/AGENTS.md | Do: DCR → authorize → login → consent → token (PKCE)
  → `load_access_token` → refresh → revoke on `make_app`; table rows for all new test files
  Sample: `tests/test_mcp_http.py` | Recipe: none | Read: tests/oauth_util.py, oauth.md
  Done when: `pytest -q tests/test_oauth_flow.py` green | Docs: tests/AGENTS.md

## Item 5. Wire auth into the server
Result: `/mcp` needs a token (OAuth or legacy); scopes, limits and identity are enforced and logged;
Caddy still filters `/mcp` by Bearer (smoke lines 181–182 still 404) | Item check: full suite, lint,
`bash ci/static.sh origin/main`, `bash ci/smoke.sh origin/main` green.

- [x] 5.1 Env and Caddy header (before auth)
  Files: docker-compose.yml, Caddyfile, ci/smoke.sh, ops/deploy.sh, .env.example | Do: mcp env
  `MCP_TOKEN`, `OAUTH_KEY`, `MCP_PUBLIC_URL: https://${MCP_DOMAIN:-localhost}` (not collector, dev,
  healthcheck); path-secret route `reverse_proxy` with `header_up Authorization "Bearer {$MCP_TOKEN}"`;
  smoke `ENV_NAMES` + `OAUTH_KEY=$(openssl rand -base64 32 | tr '+/' '-_')`, mask and log check of it;
  deploy.sh format check `^[A-Za-z0-9_-]{43}=$` | Sample: P12 S04 deploy checks | Recipe: none
  Read: docs/architecture/deploy.md, oauth.md «Caddy», «Env» | Done when: static + smoke green
  Docs: deploy.md «Env», «Compose services»
- [x] 5.2 `metadata.py`
  Files: app/oauth/metadata.py, tests/test_oauth_metadata.py, tests/snapshots/ | Do: AS metadata = SDK
  `build_metadata` with overrides (auth methods `["none"]`, `scopes_supported` `tg:*`+`offline_access`,
  `["S256"]`); PRM (`resource` exact, `tg:*`, one issuer); two `Route`s | Sample: snapshot fixture use in
  `tests/test_status.py` `test_full_snapshot` | Recipe: 4 (snapshots) | Read: SDK `routes.py`,
  `handlers/metadata.py`; oauth.md «Metadata» | Done when: snapshots green | Docs: oauth.md
- [x] 5.3 `server.py` wiring and old HTTP tests
  Files: app/mcp/server.py, tests/test_mcp_http.py, tests/oauth_util.py, docs/architecture/mcp-tools.md
  Do: `Provider(pool)`, `AuthSettings` (A.9; only the provider), pages via `custom_route`, `build_app`
  inserts the metadata routes at `routes[0]` and asserts auth is on; token fixture for the three old tests
  | Sample: `test_initialize_list_call` | Recipe: none | Read: SDK `server/mcpserver/server.py`,
  `lowlevel/server.py` `streamable_http_app`; oauth.md | Done when: tests (no token → 401 with
  `resource_metadata=`, legacy Bearer works, kill switch, no `OAUTH_KEY` → `/login` 404 while legacy works,
  metadata served at the well-known paths) green | Docs: mcp-tools.md «Server and transport»
- [x] 5.4 `require_scope` and `insufficient_scope`
  Files: app/oauth/scopes.py, app/mcp/calllog.py, app/mcp/tools/channels.py, app/common/errors.py,
  docs/concept.md | Do: `require_scope` (no token = allowed); check in `logged` before the tool (answer line,
  `ok=false`, no exception), `channels` after `action in ACTIONS`; code in `CODES` + concept Errors line;
  snapshot of the line; HTTP test with a read-only token | Sample: `logged` + `test_mcp_transport.py`
  Recipe: 3 (errors), 4 | Read: app/mcp/AGENTS.md, oauth.md «Scopes» | Done when: suite green
  Docs: app/mcp/AGENTS.md, mcp-tools.md «Call log»
- [x] 5.5 Identity in `tool_calls`
  Files: app/mcp/calllog.py, tests/test_mcp_http.py, tests/test_mcp_transport.py | Do: `_insert` writes
  `client_id`, `subject` from `get_access_token()` (NULL in-memory); test through TestClient
  Sample: `tool_call_count` | Recipe: 1 (readers of the table) | Read: app/mcp/calllog.py
  Done when: suite green | Docs: database.md, mcp-tools.md «Call log»
- [x] 5.6 Write limits (`limit`)
  Files: app/mcp/calllog.py, docs/concept.md, docs/architecture/mcp-tools.md, tests/test_mcp_http.py
  Do: after the scope check: used = `ok=true` rows of the last hour by subject (`channels`: write actions,
  `add` by targets) + this call > `write_limits[tool]` → `limit` line, `ok=false`; concept says when `limit`
  is returned; snapshot | Sample: 5.4 | Recipe: 8 (plan of the count by `tool_calls_subject_at_idx`)
  Read: oauth.md «Write limits» | Done when: suite green | Docs: concept, mcp-tools.md, app/mcp/AGENTS.md

## Item 6. Caddy routes, ops scripts, smoke
Result: claude.ai discovery reaches the app; browser pages are public; logs hold no code, state, cookie
| Item check: full suite, `bash ci/static.sh origin/main`, `bash ci/smoke.sh origin/main` green.

- [x] 6.1 Caddyfile routes, logs, HSTS
  Files: Caddyfile, docs/architecture/deploy.md | Do: A.12 (IP-filtered app routes incl. `/mcp` always
  proxied; public `/authorize`, `/login`, `/consent` with `request_body max_size 8KB`; path secret with
  `header_up`; the rest empty 404; HSTS; log filters in both blocks) | Sample: current Caddyfile
  Recipe: none | Read: deploy.md «Access to MCP», «Logs», oauth.md «Caddy»
  Done when: `bash ci/static.sh origin/main` green | Docs: deploy.md
- [x] 6.2 Smoke checks
  Files: ci/smoke.sh, docs/architecture/deploy.md «CI» | Do: lines 181–182 → 401 + `resource_metadata=`
  (headers via `-D`); PRM, AS metadata 200 allowed / 404 blocked; `/authorize` reachable from a blocked
  IP; `/login` 404 closed; path secret with `Bearer evil` → 200; `app.cli.oauth open 5`, POST `/login`
  with `X-Forwarded-For: 1.2.3.4` → `login_attempts` has no `1.2.3.4`; logs lack `code=`, `state=`,
  secrets, `OAUTH_KEY` | Sample: `expect`, `logs_clean` | Recipe: none | Read: ci/smoke.sh, oauth.md
  Done when: `bash ci/smoke.sh origin/main` green | Docs: deploy.md
- [x] 6.3 `restore.sh`, `rotate-secret.sh`
  Files: ops/restore.sh, ops/rotate-secret.sh, ops/AGENTS.md, docs/architecture/deploy.md | Do: live
  restore runs `python -m app.cli.oauth after-restore` after healthy start; `token` recreates
  `mcp caddy` (`--force-recreate`), texts name legacy vs the OAuth connector | Sample: current scripts
  Recipe: none | Read: deploy.md «Backups», «Secret rotation» | Done when: static green | Docs: these

## Item 7. Registry, CHECKLIST, README, CHANGELOG
Result: the author's docs describe the new access and the runbook | Item check: `bash ci/static.sh origin/main` green.

- [x] 7.1 Known issues
  Files: docs/audit/known-issues.md, folder AGENTS.md «Known issues» | Do: delete A18; rewrite A1 (only
  `page_chars` and transport flags with A27); A19 stays; new N49… (scopes not a boundary; `resource` not
  checked at `/token`; DCR `client_secret_post` refusal unverified live; legacy until P14)
  Sample: P12 N48 row | Recipe: none | Read: docs/audit/known-issues.md | Done when: static green | Docs: these
- [x] 7.2 CHECKLIST, README, CHANGELOG (Russian)
  Files: docs/CHECKLIST.md, README.md, CHANGELOG.md | Do: setup section: `OAUTH_KEY`, user-create, OAuth
  connector; «Открытые шаги»: steps of item 8, `timedatectl`, after-restore (`user-reset` if reset after the
  dump, `ops/oauth.sh legacy`), runbook A.14; README access section; CHANGELOG `## P13` | Sample: P12 entries
  Recipe: none | Read: CHECKLIST sections 1, 3, «Восстановление», «Открытые шаги» | Done when: static green | Docs: these
- [x] 7.3 Docs sweep
  Files: any stale doc | Do: `git grep -n` for `fastmcp`, `no authentication`, `Request headers`, old `404`
  of `/mcp`, `A18`; fix to the code | Sample: none | Recipe: none | Read: grep hits only
  Done when: static green, no stale hit | Docs: these

## Item 8. Live check (author)
Result: claude.ai connects through OAuth and calls are signed in `tool_calls` | Item check: the steps below.

- [ ] 8.1 STOP — author: PR with green CI, merge; on the server add `OAUTH_KEY` (`openssl rand -base64 32 |
  tr '+/' '-_'`) to `.env` before deploying, `timedatectl` shows NTP synchronized, `ops/deploy.sh`.
- [ ] 8.2 STOP — author: `ops/oauth.sh user-create`, TOTP into the authenticator app; `ops/oauth.sh open`;
  disable the old connector for the check; add a connector `https://mcp.mcp-tg-reader.xyz/mcp`; log in;
  call `status`, `channels list`, `mark_read`; `ops/oauth.sh events` (DCR refusals by auth method).
- [ ] 8.3 STOP — author: «Needs approval» for `mark_read`, `remember`, `memory_rewrite`, `channels` (A19)
  and check; choose the date for `ops/oauth.sh legacy until`.

## Done when (whole plan)
Full suite (`pytest -q -n auto`), lint, `bash ci/static.sh origin/main`, `bash ci/smoke.sh origin/main`
green; migration 008 applies on a clean DB and on the BASE volumes (smoke); `git diff main` checked
against Hard rules and invariants (no secret in logs, `state`, `tool_calls`, `oauth_events`); merging
into `main` is the author's, through a PR with green CI.

## Report
(after each item and at the end: subtasks → commits, checked, simplified, doubts)

## Appendix A. Design (copied into `docs/architecture/oauth.md` by 1.1)
A.1 SDK 2.3.0 facts: route order in `streamable_http_app` = SDK auth routes, `/mcp`, PRM, `custom_route`
(first match wins); `build_metadata` hardcodes `client_secret_post`/`basic`; AS `scopes_supported` =
`ClientRegistrationOptions.valid_scopes`, PRM = `AuthSettings.required_scopes`; 401 `WWW-Authenticate:
Bearer error="invalid_token", error_description, resource_metadata` only with `resource_server_url`; non-empty
`required_scopes` → 403 if any missing; DCR without `token_endpoint_auth_method` → SDK sets
`client_secret_post` and a secret before `register_client`; `/authorize` checks `client.validate_scope`
(client `scope` from `get_client`) before the provider (`invalid_scope`); `/token` code: load → SDK checks
client_id, `expires_at` (`time.time()`), `redirect_uri` (if explicit), PKCE S256 → exchange; refresh: load →
each requested scope must be in `RefreshToken.scopes` → exchange(client, token, scopes); `resource` of
`/token` never reaches the provider; `/revoke` calls `load_access_token` then `load_refresh_token`, revokes
only if `client_id` matches; JSON `/token` → 401 `invalid_client`; `validate_issuer_url`: http only for
localhost; `custom_route` has no body limit; `AuthSettings` reads no env; `mcp` is built at import.
A.2 claude.ai: callbacks `https://claude.ai/api/mcp/auth_callback` and `https://claude.com/api/mcp/auth_callback`;
scopes = PRM `scopes_supported` + `offline_access` if in AS; PKCE S256; DCR on each new connection (CIMD
only if declared); first `authorization_servers` only; PRM `resource` = the typed URL exactly; discovery,
DCR, token from Anthropic IPs, 10 s timeout (30 s refresh); refresh on 401 and 5 min before expiry, expects
`invalid_grant` for a dead refresh.
A.3 Login window: `/login`, `/consent` 404 unless `state.oauth_login_until` > now (`ops/oauth.sh open [min]`,
default 10, max 60; `close`); a successful consent closes it. Reason: Anthropic IPs are shared, any user can
register a client and send the owner an `/authorize` link. `authorize()` checks the window first (closed →
`access_denied`, nothing written), then resource, then live pending ≤ 3 (`temporarily_unavailable`). Pending
lives 5 min, consumed atomically; `redirect_uri`, `state` come from the DB. Consent shows client age,
pending age, last 6 of `client_id` (all claude.ai clients are named «Claude»). No web session after consent.
A.4 Password: scrypt N=2^14 r=8 p=1 maxmem 64 MiB, params in the hash string, `to_thread` +
`Semaphore(1)` (mcp `mem_limit` 256m); limits before hashing; every POST `/login` counted first; dummy hash
for an unknown login, same answer; no hard lockout, `unlock` resets, `open` does not. TOTP: stdlib hmac,
30 s, 6 digits, ±1, `compare_digest`; `last_totp_step` set by `UPDATE … WHERE last_totp_step < :s` after a
right password. Password via getpass/stdin, ≥ 16 chars; `otpauth://` and base32 printed once, never stored.
A.5 `OAUTH_KEY`: Fernet (urlsafe base64 of 32 bytes, 44 chars; `openssl rand -base64 32 | tr '+/' '-_'`), in
`.env` only; missing/invalid → OAuth login off (`/login`, `/consent` 404, `user-create` refuses), one log
line without the value; `/mcp`, legacy, `/healthz` keep working. Key change = new key + `user-reset`; new VPS:
copy the key or `user-reset`. `restore.sh` on the live DB runs `after-restore` (revoke-all, close window,
print legacy state and last `reset_at`).
A.6 Scopes: `tg:read` = `echo`, `guide`, `status`, `fetch_new`, `get_posts`, `channel_posts`, `search`,
`memory_read`, `channels list`; `tg:write` = `mark_read`, `remember`, `memory_rewrite`, `channels add`,
`pause`, `resume`, `set_side`; `tg:delete` = `channels archive`, `set_groups` (`DROP_GROUPS`). No token
(in-memory `Client(mcp)`) = allowed; over HTTP RequireAuthMiddleware guarantees a token.
A.7 Tokens: access 1 h, refresh 30 d sliding with rotation, code 60 s one-shot. Code: load of a used code
revokes tokens with its `code_hash`, returns None; exchange consumes atomically (0 rows → `invalid_grant`), so
a wrong verifier does not burn the code. Refresh: unused → returned; used within `refresh_grace_s` (10) by
the same client with grace unused → returned, exchange issues a new pair in the same family and sets
`grace_used_at`; otherwise the family and its access tokens are revoked, None. Side effects in `load_*` only
revoke; issuing only in `exchange_*`. `RefreshToken.scopes` = requested ∪ granted; exchange grants
requested-in-call ∩ granted (all granted if none sent). Revoke = whole family; `revoked_at` read every call.
Resource: compared in `authorize()` like the SDK (`AnyHttpUrl`, trailing slash ignored); foreign →
`invalid_target`; none → canonical; stored in pending, code, tokens; `validate_token_resource=True`.
A.8 DCR: exactly one redirect URI, `str(uri)` equal to one of `state.oauth_redirect_uris`; auth method only
`none` (else `RegistrationError("invalid_client_metadata")` + event with the value); stored `scope` = sent ∪
`tg:*` ∪ `offline_access` (≤ 512 chars); `client_name` ≤ 64 printable, no RTL / control chars; `logo_uri`,
`client_uri`, `jwks_uri` dropped; `oauth_clients_max` 20 (evict oldest without tokens; never one with tokens),
`oauth_register_per_min` 10 global; a client without tokens lives `oauth_client_idle_s` (1 h).
A.9 Settings and pages: `AuthSettings(issuer_url=MCP_PUBLIC_URL, resource_server_url=<…>/mcp,
validate_token_resource=True, client_registration_options=ClientRegistrationOptions(enabled=True,
default_scopes=[tg:*, offline_access]), revocation_options=RevocationOptions(enabled=True))`; only
`auth_server_provider` passed. Own routes at `routes[0]`: `/.well-known/oauth-authorization-server`
(auth methods `["none"]`, scopes `tg:*`+`offline_access`, `["S256"]`) and
`/.well-known/oauth-protected-resource/mcp` (`resource` exact, `tg:*`, `[issuer]`). Consent checkboxes for
requested `tg:*` (none → all three), `tg:delete` unchecked; `offline_access` without a box; the token answer
names granted scopes. Pages: cookie `__Host-tgr_tx` (`Secure`, `HttpOnly`, `SameSite=Strict`), CSRF bound to
pending; POST needs `Origin == MCP_PUBLIC_URL` and `Sec-Fetch-Site: same-origin` if present; output via
`html.escape(quote=True)`; headers `Referrer-Policy: same-origin` (not `no-referrer`: POST would send
`Origin: null`), CSP `default-src 'none'; style-src 'sha256-…'; frame-ancestors 'none'; base-uri 'none'` (no
`form-action`: Chrome applies it to the redirect after POST), `X-Content-Type-Options: nosniff`,
`Cache-Control: no-store`; 303 redirects; one generic login error; absolute URLs only from `MCP_PUBLIC_URL`.
Real client IP = `request.client.host` (Caddy overwrites XFF; uvicorn `proxy_headers`).
A.10 DDL (008, add-only): `oauth_clients (client_id text PK, info jsonb NOT NULL, created_at)`;
`oauth_authz_requests (tx_hash text PK, client_id → oauth_clients ON DELETE CASCADE, params jsonb (state,
redirect_uri, redirect_uri_provided_explicitly, code_challenge, scopes, resource), csrf_hash, login_ok_at,
created_at, expires_at NOT NULL)`; `oauth_codes (code_hash PK, client_id → cascade, subject, scopes text[],
requested_scopes text[], resource, code_challenge, redirect_uri, redirect_uri_provided_explicitly,
created_at, expires_at, used_at)`; `oauth_tokens (token_hash PK, kind CHECK IN ('access','refresh'), client_id →
cascade, subject, scopes, requested_scopes, resource, family_id uuid, code_hash, created_at, expires_at,
used_at, grace_used_at, revoked_at; indexes family_id, code_hash)` — used refresh rows kept until
`expires_at`; `users (login text UNIQUE, reader_id → readers UNIQUE, password_hash, totp_secret bytea
(Fernet), last_totp_step bigint DEFAULT 0, created_at, reset_at)`; `login_attempts (key text PK = ip/64 or
'global', window_start, count, fails, next_at)`; `oauth_events (id bigserial, at, event, client_id, ok,
detail, ip)`; `tool_calls` + `client_id text`, `subject text`, index `tool_calls_subject_at_idx (subject,
at)`. Expired OAuth rows, `login_attempts`, `oauth_events` (30 days, ≤ 50 000 rows, IP ≤ 30 days, junk not
logged) are cleaned on each write to them.
A.11 State keys: `oauth_login_until` null · `oauth_login_open_min` 10 · `oauth_login_open_max_min` 60 ·
`oauth_pending_max` 3 · `oauth_pending_s` 300 · `oauth_code_s` 60 · `oauth_access_s` 3600 ·
`oauth_refresh_days` 30 · `refresh_grace_s` 10 · `oauth_redirect_uris` [claude.ai, claude.com callbacks] ·
`oauth_clients_max` 20 · `oauth_client_idle_s` 3600 · `oauth_register_per_min` 10 · `oauth_events_days` 30 ·
`oauth_events_max` 50000 · `login_ip_per_hour` 10 · `login_per_hour` 30 · `login_delay_s` 2 ·
`login_delay_max_s` 300 · `legacy_enabled` true · `legacy_until` null · `write_limits` (Assumptions).
A.12 Caddy: from `ALLOWED_IPS`: `/mcp` (always proxied: the app answers 401), `/token`, `/register`,
`/revoke`, exact `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource/mcp`;
path secret `/<MCP_PATH_SECRET>/mcp` → `strip_prefix` + `header_up Authorization "Bearer {$MCP_TOKEN}"`
(client value replaced); public: `/authorize`, `/login`, `/consent` (`request_body max_size 8KB`); all else
empty 404; HSTS; log filters (`default` and site) delete `request>uri`, `request>headers>Authorization`,
`Referer`, `Cookie`, `resp_headers>Location`, `Set-Cookie`; port 8000 `expose` only; `MCP_TOKEN` in mcp and
caddy env only.
A.13 `ops/oauth.sh`: `user-create`, `user-reset`, `open [min]`, `close`, `unlock`, `clients`, `tokens`
(prefixes), `revoke-all`, `after-restore`, `events` (+ login failures 24 h, DCR refusals),
`legacy on|off|until <date>`; `rotate-secret.sh token` recreates `mcp caddy`.
A.14 Incident runbook: `oauth.sh close` → `revoke-all` → `user-reset` → `rotate-secret.sh path` and `token`
→ read `oauth_events` and `tool_calls` by `subject`, `client_id`.
A.15 Threats: a phishing `/authorize` link from another claude.ai user (window + consent details); password
guessing (window, limits, TOTP); stolen access token (1 h, revoke); stolen refresh (rotation, replay kills
family); dump leak (hashes only, TOTP encrypted, key not in dumps); legacy secret leak (kill switch, P14).
