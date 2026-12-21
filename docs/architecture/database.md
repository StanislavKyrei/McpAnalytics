# Database

Source: concept «Database». On a mismatch the code (`db/migrations/`) is right; fix this topic in the same change. `A<n>`/`N<n>` = a row of `docs/audit/known-issues.md`.

## Migrations
- Files `db/migrations/NNN_name.sql`, applied by `app/common/migrate.py` on `mcp` start (or `python -m app.common.migrate`) under advisory lock `7301`, each file in its own transaction (no `BEGIN`/`COMMIT` in files; a plpgsql `BEGIN … END` inside `$$` is fine), forward-only. Never edit an applied file.
- `schema_migrations (version int PK, name text, applied_at)` is created by the runner itself (`migrate.py` `CREATE_TABLE`), not by a migration.
- The collector starts only when `migrate.pending()` is empty.
- Tests: the per-process template DB is migrated by the same runner (`tests/conftest.py`), so every test run checks migrations on a clean DB.

| File | Contents |
|---|---|
| `001_init.sql` | concept SQL (comments translated to English) + `card_history` trigger + `readers (1,'owner')` |
| `002_collector.sql` | `channels.joined_at timestamptz` (real joins, rolling 24 h join limit), `channels.old_usernames text[] NOT NULL DEFAULT '{}'` (previous names for old refs) |
| `003_memory.sql` | unique indexes against memory duplicates: `dossier_ref_uq` on `dossier (COALESCE(channel_id, 0), topic_id, post_id, kind) WHERE post_id IS NOT NULL`, `forecasts_post_statement_uq` on `forecasts (post_id, statement)` |
| `004_subscription.sql` | `channels.member boolean NOT NULL DEFAULT false` (the account is in the channel), `channels.history_days int` `CHECK 1–365` (per-channel history depth, NULL = `state.history_days`); sets `member = true` for `active` and `paused` rows |
| `005_review_fixes.sql` | integrity held by the schema (N26, A17): `posts_channel_post_uq` `UNIQUE (channel_id, id)` (target of the memory foreign keys), `posts_dup_of_check` `CHECK (dup_of <> id)`, `posts_dup_idx` on `dup_of` where set (A6); generated `posts.norm` + trigram GIN `posts_norm_trgm_idx` (A5); `dossier_post_channel_fk`, `forecasts_post_channel_fk` `FOREIGN KEY (channel_id, post_id) REFERENCES posts (channel_id, id)`; `forecasts_closed_check` `CHECK ((status = 'open') = (closed_at IS NULL))`; unique `dossier_note_uq` on `dossier (topic_id, text) WHERE kind = 'note'`; unique `channels_invite_uq` on `invite` where set; drops `cards_text_check`, `cards_head_check` (A15); trigger `read_state_forward_trg` (`BEFORE UPDATE`, `read_state_forward()`) |
| `006_dossier_text_dedup.sql` | drops `dossier_ref_uq`; unique `dossier_ref_text_uq` on `dossier (COALESCE(channel_id, 0), topic_id, post_id, md5(text)) WHERE post_id IS NOT NULL` (no `kind`: rows with different texts may cite one post in a topic) |
| `007_tg_read_marks.sql` | `channels.tg_read_id bigint NOT NULL DEFAULT 0` (msg_id up to which the collector marked the channel read in Telegram) |
| `008_oauth.sql` | OAuth (P13, `oauth.md` «Tables»): `oauth_clients`, `oauth_authz_requests`, `oauth_codes`, `oauth_tokens` (`kind` `CHECK`, indexes `oauth_tokens_family_idx`, `oauth_tokens_code_idx`), `users`, `login_attempts`, `oauth_events`; `tool_calls.client_id`, `tool_calls.subject` (`text`, nullable) and index `tool_calls_subject_at_idx (subject, at)` |
| `009_oauth_review_fixes.sql` | `tool_calls.writes int` (what a call counts against `write_limits`; NULL on older rows), `oauth_authz_requests.subject text` (who logged in, set with `login_ok_at`) |

## Tables
- `channels` — one row per source. `status` ∈ `new, joining, active, paused, archived, error` (`CHECK`); `username` unique case-insensitively (`channels_username_uq` on `lower(username)`, NULLs allowed); `tg_id` unique (`channels_tg_id_key`: `joins.py` `TG_ID_KEY` matches this name to detect a duplicate channel, N23). Also `kind` (`telegram`), `access_hash`, `title`, `side`, `error`, `added_at`. `invite` is a secret: never returned by MCP, never logged. `last_collected_id` only grows. `invite` is unique where set (`channels_invite_uq`, 005). `joined_at` is set only on a real join (002). `old_usernames` holds replaced usernames, each once, a case-only change is not a rename (002); filled at identification (`Joiner._save`) and by the channels check once per `recheck_hours` (`recheck.check_channels`, `active`/`paused` only), so a rename shows up within `recheck_hours`. `member` = the account is in the channel, default `false`; `history_days` = history depth of this channel, NULL = `state.history_days`, `CHECK (history_days BETWEEN 1 AND 365)` (004). `tg_read_id` = the read mark already sent to Telegram (`app/collector/readmarks.py`), only grows by `GREATEST`, 0 = none (007). `last_polled_at` = the last successful collect of an `active` channel (`poll.py` `POLLED`); on a `new`/`joining` row it is the time of the last answered invite check (`joins.py` `CHECKED`): a row with «заявка подана, ждём одобрения» is checked again only `recheck_hours` later (N24); other statuses do not use it.
- `channel_groups (channel_id, grp)` — group membership, PK on both.
- `readers (id, name)` — one row `(1, 'owner')` inserted by `001`.
- `read_state (reader_id, channel_id, read_until_id)` — read mark; `read_until_id` only moves forward: the writers compare (`mark_read` `ADVANCE`, `joins.py` `READ_ALL`) and the trigger `read_state_forward_trg` (005) keeps `GREATEST(OLD, NEW)` on any UPDATE, so a lower value is silently ignored.
- `posts` — natural key `UNIQUE (channel_id, msg_id)` (upsert target); `UNIQUE (channel_id, id)` (`posts_channel_post_uq`, 005) is the target of the memory foreign keys. `tsv` is generated: `to_tsvector('russian', text) || to_tsvector('english', text)`, recomputed on every text change. `norm` is generated (005): the text without links, hashtags and emoji, whitespace collapsed (values fixed by `tests/test_schema.py` `test_posts_norm`); `dedup.py` `MATCHES` compares it with `%` through `posts_norm_trgm_idx`. Indexes: `tsv` GIN, `text` trigram GIN, `norm` trigram GIN (`posts_norm_trgm_idx`), `(channel_id, date)`, albums `(channel_id, grouped_id)`, forwards `(fwd_from_chat_id, fwd_from_msg_id)`, `dup_of` where set (`posts_dup_idx`); `search.py` `SEARCH` reads `tsv` GIN (exact) and `text` trigram GIN (fuzzy), `tsv` has no Ukrainian (A21). `dup_of` → original post, never the post itself (`posts_dup_of_check`); `edited_at`, `deleted_at` are set by `recheck.py`; `deleted_at` keeps the text. `collected_at` = insert time; `views_updated_at` = when `views` was last measured (resonance needs it ≥ 1 day after the post).

### Collector writes (`app/collector/store.py`)
Each function takes a connection; the caller owns the transaction.
- `upsert_posts(conn, channel_id, posts) -> int` (new rows): upsert of `Post`s on `(channel_id, msg_id)`; a repeat updates `text`, `media_kind`, `views`, `forwards`, `views_updated_at` and leaves `dup_of`, `is_ad`, `edited_at`, `deleted_at`. New rows are found via PG 18 `RETURNING id, old.id IS NULL`; only they get `is_ad` (`ads.is_ad`) and then `dedup.mark_dups` (`collector.md`). Album parts are plain rows, so an album split over two passes ends up whole.
- `advance_collected(conn, channel_id, msg_id)`: `last_collected_id = GREATEST(…)`.
- `set_channel_error(conn, channel_id, error, status=None)`: writes `error` (`None` clears), `status` only if given. Text = fixed text or class name, never an invite hash.
- `update_username(conn, channel_id, username)`: the replaced name is appended to `old_usernames` unless it is already there or only the case changed.
- `write_last_pass(conn, at, new_posts, errors, fatal=None, net=False)`: `state.last_pass`, `at` converted to UTC; `fatal` (class name of a failed connect or session probe) adds the key `fatal`; with `net` (a network error) also `net: true`.

### Memory
- `cards (channel_id NULL = _global, text, head, version)` — one card per channel and one `_global` (`cards_channel_uq` on `COALESCE(channel_id, 0)`). `memory_rewrite` updates only with the read `version`; `app/cli/memory.py` `card-restore` writes `version + 1` without a check. Lengths are limited only by `state.card_max`/`head_max` in `memory_rewrite` (the `CHECK`s were dropped in 005).
- `card_history` — trigger `cards_history_trg` (`BEFORE UPDATE ON cards`, function `card_history_keep()`) copies the old row (`channel_id, version, text, head`) on every UPDATE.
- `topics (title, norm UNIQUE)` — `norm`: lower, ё→е, no punctuation; trigram GIN `topics_trgm_idx` on `norm` for similar-topic lookup.
- `dossier (channel_id NULL = _global, topic_id, kind, date, text, post_id, covers_until, revoked_at)`; `kind` ∈ `entry, shift, summary, note`. `CHECK`s:
  - in a channel every non-summary row has `post_id`;
  - `covers_until` is set exactly for `summary`;
  - `note` (the reader's own words) only in `_global`.
  Foreign key `dossier_post_channel_fk` (005): `(channel_id, post_id)` → `posts (channel_id, id)`, so a channel row references a post of that channel; `_global` rows (`channel_id` NULL) take any post.
  Index `dossier_topic_idx` on `(COALESCE(channel_id, 0), topic_id, date)`; unique `dossier_ref_text_uq` (006, replaced `dossier_ref_uq` of 003) on `(COALESCE(channel_id, 0), topic_id, post_id, md5(text))` where `post_id` is set: rows with different texts may cite one post in a topic, a repeated text (channel + topic + ref + text, any `kind`: an `entry` and a `shift` with the same text too) raises `UniqueViolation`; md5 keeps long texts within the btree key size; unique `dossier_note_uq` (005) on `(topic_id, text)` of notes: a note text is stored once per topic. Reading rules and sizes: `memory.md`.
- `forecasts (channel_id, post_id NOT NULL, made_at, deadline, deadline_estimated, statement ≤ 400, status, outcome_note, outcome_url, closed_at)`; `status` ∈ `open, hit, miss, unclear`; partial index `forecasts_open_idx` on `deadline` for open ones; unique `forecasts_post_statement_uq` (003) on `(post_id, statement)`; `forecasts_post_channel_fk` (005): the post is of the forecast's channel; `forecasts_closed_check` (005): `open` ⇔ `closed_at` NULL (`remember` outcome sets both).

### Service
- `digests (reader_id, scope, posts_count, text)` — saved by `mark_read`; `scope` = its `scope` argument (a part's label, `часть 1/3 · Экономика`), else the group, else `all`; the same text is not saved twice.
- `tool_calls (at, tool, args jsonb, ms, out_chars, ok, client_id, subject, writes)` — every MCP call (`app/mcp/calllog.py`); no memory or digest texts in `args` (`TEXT_KEYS`). `client_id`, `subject` (008) = the caller's OAuth identity (`calllog._insert`, from `get_access_token()`; legacy: `legacy`, `legacy`), NULL without a token (the in-memory `Client(mcp)`); never the token; index `tool_calls_subject_at_idx (subject, at)` serves the write-limit count, the sum of `writes` (009; `oauth.md` «Write limits»). Both tables grow without cleanup (A23).

### OAuth (008)
Meaning, writers and cleanup: `oauth.md` «Tables». Codes, tokens, `tx` and CSRF are stored only as sha256 hex (`*_hash` columns), all times `timestamptz`, TTLs against the DB `now()`.
- `oauth_clients (client_id PK, info jsonb NOT NULL, created_at)`.
- `oauth_authz_requests (tx_hash PK, client_id, params jsonb NOT NULL, csrf_hash, login_ok_at, subject, created_at, expires_at NOT NULL)` — pending requests; `subject` (009) is set with `login_ok_at`.
- `oauth_codes (code_hash PK, client_id, subject, scopes text[], requested_scopes text[], resource, code_challenge, redirect_uri, redirect_uri_provided_explicitly, created_at, expires_at, used_at)`.
- `oauth_tokens (token_hash PK, kind, client_id, subject, scopes, requested_scopes, resource, family_id uuid, code_hash, created_at, expires_at, used_at, grace_used_at, revoked_at)`; `kind` ∈ `access, refresh` (`CHECK`); indexes `oauth_tokens_family_idx`, `oauth_tokens_code_idx`.
- `client_id` of pending, codes and tokens → `oauth_clients ON DELETE CASCADE` (deleting a client drops its rows). Only `used_at`, `grace_used_at`, `revoked_at`, `csrf_hash`, `login_ok_at`, `code_hash` may be NULL there.
- `users (id PK, login UNIQUE, reader_id UNIQUE → readers, password_hash, totp_secret bytea (Fernet), last_totp_step bigint DEFAULT 0, created_at, reset_at)` — one login per reader.
- `login_attempts (key PK, window_start, count, fails, next_at)` — `key` = IP, its `/64` for IPv6, or `'global'`; `count`, `fails` default 0.
- `oauth_events (id bigserial PK, at, event, client_id, ok NOT NULL, detail, ip)` — `client_id` has no foreign key (events outlive clients, refused registrations have none); `ip` is `text`.
- `state (key PK, value jsonb)` — tunables and service marks, see below.

## `state` keys
`app/common/state.py`: `DEFAULTS` holds every key (`None` = no value until written); `get_state(conn, key)` returns the row value or the default (unknown key without a row → `KeyError`); `set_state(conn, key, value)` upserts a JSON value. The caller owns the transaction. No secrets in `state`. `tests/test_schema.py` `test_defaults_cover_concept_keys` checks that `DEFAULTS` equals the concept key list.

Tunables are written only by hand SQL on the server (`docs/CHECKLIST.md`); code writes only `flood_until`, `join_flood_until`, `last_pass`, `last_recheck_at`, `guide`, `backup_pulled_at`, `oauth_login_until`, `legacy_enabled`, `legacy_until`. Readers: collector modules are `app/collector/*.py`, tools are `app/mcp/tools/*.py`, OAuth modules (`store.py`, `provider.py`, `login.py`) are `app/oauth/*.py` (design: `oauth.md` «State keys»; the code lands in later P13 subtasks). The collector reads its keys per pass (`tg.py` `Tg.create`) or per call, so a change applies without a restart.

| Key | Default | Meaning | Read (r) / written (w) by |
|---|---|---|---|
| `poll_minutes` | 20 | collector pass period | r `poll.py` |
| `history_days` | 30 | history loaded for a new channel unless `channels.history_days` is set | r `joins.py` |
| `recheck_hours` | 6 | recheck period; also the least interval between invite checks of a pending join request (N24) | r `recheck.py`, `joins.py` |
| `recheck_days` | 3 | how old posts are rechecked | r `recheck.py` |
| `join_per_day` | 15 | joins per rolling 24 h | r `joins.py`, `channels`, `status` |
| `join_per_pass` | 1 | joins per collector pass | r `joins.py`, `channels` (`targets` answer) |
| `resolve_per_pass` | 5 | username resolves per pass for queued channels | r `joins.py` |
| `join_flood_until` | — | ISO 8601 UTC; no join-area Telegram calls (joins, invites, leaves, resolves) until then | r/w `tg.py`; r `status`, `channels` |
| `flood_wait_max_s` | 30 | longer FloodWait → `flood_until` | r `tg.py` |
| `flood_until` | — | ISO 8601 UTC; no Telegram calls until then | r/w `tg.py`; r `status` |
| `request_gap_s` | 1 | min seconds between starts of two Telegram requests | r `tg.py` |
| `flood_extra_s` | 5 | added to a waited-out FloodWait and to `flood_until` | r `tg.py` |
| `flood_retries` | 2 | FloodWait retries per request before `flood_until` | r `tg.py` |
| `batch_size` | 100 | messages per history / recheck request | r `poll.py`, `joins.py` |
| `dup_similarity` | 0.8 | trigram similarity for duplicates | r `dedup.py` |
| `dup_window_days` | 7 | duplicate search window | r `dedup.py` |
| `page_chars` | 40000 | max MCP response size (A1); read only by `state.get_page_chars`: below `PAGE_MIN` (2000, a constant of `state.py`, not a key) every reader answers `ERROR server_error: state.page_chars <N> is below 2000. …` (N34) | r `status`, `fetch_new`, `posts`, `search`, `channels`, `memory_read`, `remember`, `guide` |
| `page_per_channel` | 15 | posts per channel per round of a page (N28) | r `fetch_new` |
| `mode_chars` | `{full: 1200, brief: 300, headlines: 120}` | post text cut per mode | r `fetch_new`, `posts`, `status` |
| `part_chars` | 90000 | budget of one unread part (chars) | r `status` |
| `parts_max` | 3 | default max number of unread parts (`status` `max_parts`) | r `status` |
| `card_max` | 4500 | card length, else `too_long`; the only limit (no DB `CHECK`) | r `memory_rewrite` |
| `head_max` | 800 | card head length, else `too_long`; the only limit (no DB `CHECK`) | r `memory_rewrite` |
| `topic_soft` | 4500 | topic size that asks for compaction | r `remember`, `memory_read`, `status`, `app/cli/memory.py` |
| `topic_max` | 6000 | topic limit: `remember` → `topic_full`, `memory_rewrite` kind=topic → `too_long` | r `remember`, `memory_rewrite` |
| `dossier_channel_max` | 100000 | channel dossier limit | r `remember`, `memory_read`, `status`, `app/cli/memory.py` |
| `topic_similar` | 0.6 | trigram similarity of a new topic's `norm` to an existing one → `similar_topic`; close titles of an unknown topic in `memory_read` | r `remember`, `memory_read` |
| `entry_max` | 400 | max text of an entry / shift / note, else `too_long` | r `remember` |
| `ref_entries_max` | 2 | max dossier rows citing one post in one channel topic (any `kind`), else `ref_limit` | r `remember` |
| `dossier_warn` | 90000 | channel dossier size above which `remember` adds `dossier_near_limit` | r `remember` |
| `forecast_min` | 5 | fewer closed (hit/miss) forecasts → «hit N of M» marked as too little data | r `app/mcp/memory_common.py` `forecast_scores` |
| `timezone` | `Asia/Tbilisi` | display timezone | r `app/common/dates.py` `local_tz` |
| `last_pass` | — | last pass `{at: ISO 8601 UTC, new_posts, errors: {channel: text}}`; a failed pass (connect or session probe) `{at, new_posts: 0, errors: {}, fatal: <ClassName>}`, plus `net: true` if Telegram was unreachable (`OSError`, `TimeoutError`) | w `store.py` `write_last_pass`; r `health.py`, `status` |
| `last_recheck_at` | — | ISO 8601 UTC start of the last finished recheck; due again after `recheck_hours` | r/w `recheck.py` |
| `pass_stale_min` | 60 | `last_pass` older than this (minutes) → unhealthy | r `health.py`, `status` |
| `gap_days` | 7 | window (days of post `date`) of the `status` line `gaps`: missing message ids per channel | r `status` |
| `backup_pulled_at` | — | ISO 8601 UTC of the last backup pull to the PC | w `ops/pull-backup.sh` (`psql` over SSH); r `status` |
| `guide` | — | rules text (JSON string) overriding `app/mcp/guide.md` when set and not empty | r `guide`; r/w/delete `app/cli/guide.py` (`ops/guide.sh`) |
| `oauth_login_until` | — | ISO 8601 UTC end of the login window; `/login`, `/consent` answer 404 unless it is in the future | r `store.py` `login_open`; w `store.py` `open_login`, `close_login` (`app/cli/oauth.py` `open` / `close`, a successful consent) |
| `oauth_login_open_min` | 10 | default minutes of `ops/oauth.sh open` | r `app/cli/oauth.py` |
| `oauth_login_open_max_min` | 60 | ceiling of `ops/oauth.sh open` minutes | r `app/cli/oauth.py` |
| `oauth_pending_max` | 3 | live pending authorize rows at once; more → `temporarily_unavailable` | r `store.py` `add_pending` |
| `oauth_pending_s` | 300 | pending authorize row lifetime (s) | r `store.py` `add_pending` |
| `oauth_code_s` | 60 | authorization code lifetime (s) | r `store.py` `add_code` |
| `oauth_access_s` | 3600 | access token lifetime (s) | r `store.py` `add_pair` |
| `oauth_refresh_days` | 30 | refresh token lifetime, sliding with rotation | r `store.py` `add_pair` |
| `refresh_grace_s` | 10 | one reuse of a rotated refresh token by the same client within this time | r `store.py` `get_token`, `use_grace` |
| `oauth_redirect_uris` | [`https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`] | redirect URIs DCR accepts (exactly one per client) | r `provider.py` `register_client` |
| `oauth_clients_max` | 20 | registered clients; the oldest client not in use (no live token, pending row or unused code) is evicted, full → refused | r `provider.py` `register_client` |
| `oauth_client_idle_s` | 3600 | life of a client not in use (s) | r `provider.py`, `store.py` |
| `oauth_register_per_min` | 10 | registrations a minute, global | r `provider.py` `register_client` |
| `oauth_events_days` | 30 | `oauth_events` older than this are cleaned | r `store.py` |
| `oauth_events_max` | 50000 | `oauth_events` rows kept | r `store.py` |
| `login_ip_per_hour` | 10 | POST `/login` per IP key (`/64` for IPv6) an hour | r `login.py` `count_attempt` |
| `login_per_hour` | 30 | POST `/login` in total an hour | r `login.py` `count_attempt` |
| `login_delay_s` | 2 | base delay after a failed login, doubled per failure | r `login.py` `count_attempt` |
| `login_delay_max_s` | 300 | login delay ceiling | r `login.py` `count_attempt` |
| `legacy_enabled` | true | legacy secrets (`MCP_TOKEN`, path secret) accepted | r `provider.py` `load_access_token`; w `app/cli/oauth.py` (`ops/oauth.sh legacy`) |
| `legacy_until` | — | ISO 8601 UTC moment legacy ends: `ops/oauth.sh legacy until <date>` = the start of that day in `state.timezone` (none = no end) | r `provider.py` `load_access_token`; w `app/cli/oauth.py` (`ops/oauth.sh legacy until`) |
| `write_limits` | `{"mark_read": 20, "remember": 30, "memory_rewrite": 60, "channels": 60}` | writes an hour per subject (`oauth.md` «Write limits») | r `app/mcp/calllog.py` `logged` |

New keys follow `docs/RECIPES.md` recipe 2: add to `DEFAULTS`, the concept list and this table in the same change.
