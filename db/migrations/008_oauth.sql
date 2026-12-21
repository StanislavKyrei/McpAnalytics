-- OAuth 2.1 authorization server of MCP (P13, docs/architecture/oauth.md «Tables»).
-- Codes, tokens, tx and CSRF values are kept only as their sha256 hex; TTLs are compared
-- with the DB now(). Expired rows are cleaned by app/oauth/store.py on each write.

-- Registered clients (DCR): the SDK client info as stored after registration.
CREATE TABLE oauth_clients (
  client_id  text PRIMARY KEY,
  info       jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Pending authorization requests (between /authorize and /consent). params: state,
-- redirect_uri, redirect_uri_provided_explicitly, code_challenge, scopes, resource.
-- Consumed by UPDATE … SET expires_at = now() … RETURNING.
CREATE TABLE oauth_authz_requests (
  tx_hash     text PRIMARY KEY,
  client_id   text NOT NULL REFERENCES oauth_clients ON DELETE CASCADE,
  params      jsonb NOT NULL,
  csrf_hash   text,                                  -- set by GET /login
  login_ok_at timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL
);

-- Authorization codes, one-shot (used_at).
CREATE TABLE oauth_codes (
  code_hash                        text PRIMARY KEY,
  client_id                        text NOT NULL REFERENCES oauth_clients ON DELETE CASCADE,
  subject                          text NOT NULL,
  scopes                           text[] NOT NULL,
  requested_scopes                 text[] NOT NULL,
  resource                         text NOT NULL,
  code_challenge                   text NOT NULL,
  redirect_uri                     text NOT NULL,
  redirect_uri_provided_explicitly boolean NOT NULL,
  created_at                       timestamptz NOT NULL DEFAULT now(),
  expires_at                       timestamptz NOT NULL,
  used_at                          timestamptz
);

-- Access and refresh tokens. A family = the tokens of one code and its rotations; used
-- refresh rows are kept until expires_at (replay detection).
CREATE TABLE oauth_tokens (
  token_hash       text PRIMARY KEY,
  kind             text NOT NULL CHECK (kind IN ('access', 'refresh')),
  client_id        text NOT NULL REFERENCES oauth_clients ON DELETE CASCADE,
  subject          text NOT NULL,
  scopes           text[] NOT NULL,
  requested_scopes text[] NOT NULL,
  resource         text NOT NULL,
  family_id        uuid NOT NULL,
  code_hash        text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz NOT NULL,
  used_at          timestamptz,
  grace_used_at    timestamptz,
  revoked_at       timestamptz
);
CREATE INDEX oauth_tokens_family_idx ON oauth_tokens (family_id);
CREATE INDEX oauth_tokens_code_idx ON oauth_tokens (code_hash);

-- Login of a reader: password (scrypt) + TOTP (secret Fernet-encrypted with OAUTH_KEY).
CREATE TABLE users (
  id             int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  login          text NOT NULL UNIQUE,
  reader_id      int NOT NULL UNIQUE REFERENCES readers,
  password_hash  text NOT NULL,
  totp_secret    bytea NOT NULL,
  last_totp_step bigint NOT NULL DEFAULT 0,         -- TOTP replay guard, only grows
  created_at     timestamptz NOT NULL DEFAULT now(),
  reset_at       timestamptz
);

-- POST /login limits: key = client IP (its /64 for IPv6) or 'global'; hour windows.
CREATE TABLE login_attempts (
  key          text PRIMARY KEY,
  window_start timestamptz NOT NULL DEFAULT now(),
  count        int NOT NULL DEFAULT 0,
  fails        int NOT NULL DEFAULT 0,
  next_at      timestamptz                           -- no login before it (delay after a failure)
);

-- OAuth journal. Never a secret, code, token, state or invite hash in detail.
CREATE TABLE oauth_events (
  id        bigserial PRIMARY KEY,
  at        timestamptz NOT NULL DEFAULT now(),
  event     text NOT NULL,
  client_id text,
  ok        boolean NOT NULL,
  detail    text,
  ip        text
);

-- Caller identity of a tool call (NULL without a token); the index serves the write-limit count.
ALTER TABLE tool_calls ADD COLUMN client_id text;
ALTER TABLE tool_calls ADD COLUMN subject text;
CREATE INDEX tool_calls_subject_at_idx ON tool_calls (subject, at);
