# Database

Source: concept «База данных». On a mismatch the code (`db/migrations/`) is right; fix this topic in the same subtask.

## Migrations
- Files `db/migrations/NNN_name.sql`, applied by `app/common/migrate.py` on `mcp` start (or `python -m app.common.migrate`) under advisory lock `7301`, each file in its own transaction (no `BEGIN`/`COMMIT` in files; a plpgsql `BEGIN … END` inside `$$` is fine), forward-only. Never edit an applied file.
- `schema_migrations (version int PK, name text, applied_at)` is created by the runner itself, not by a migration (the concept SQL's `version text` line is dropped from `001_init.sql`).
- The collector starts only when `migrate.pending()` is empty.
- Tests: the per-process template DB is migrated by the same runner (`tests/conftest.py`), so every test run checks migrations on a clean DB.

| File | Contents |
|---|---|
| `001_init.sql` | concept SQL (comments translated to English) + `card_history` trigger + `readers (1,'owner')` |
| `002_collector.sql` | `channels.joined_at timestamptz` (real joins, rolling 24 h join limit), `channels.old_usernames text[] NOT NULL DEFAULT '{}'` (previous names for old refs) |
| `003_memory.sql` | unique indexes against memory duplicates: `dossier_ref_uq` on `dossier (COALESCE(channel_id, 0), topic_id, post_id, kind) WHERE post_id IS NOT NULL`, `forecasts_post_statement_uq` on `forecasts (post_id, statement)` |

## Tables
- `channels` — one row per source. `status` ∈ `new, joining, active, paused, archived, error` (`CHECK`); `username` unique case-insensitively (`channels_username_uq` on `lower(username)`, NULLs allowed); `tg_id` unique. `invite` is a secret: never returned by MCP, never logged. `last_collected_id` only grows. `joined_at` is set only on a real join (002). `old_usernames` holds replaced usernames, each once, a case-only change is not a rename (002).
- `channel_groups (channel_id, grp)` — group membership, PK on both.
- `readers (id, name)` — one row `(1, 'owner')` inserted by `001`.
- `read_state (reader_id, channel_id, read_until_id)` — read mark; `read_until_id` only moves forward.
- `posts` — natural key `UNIQUE (channel_id, msg_id)` (upsert target). `tsv` is generated: `to_tsvector('russian', text) || to_tsvector('english', text)`, recomputed on every text change. Indexes: `tsv` GIN, `text` trigram GIN, `(channel_id, date)`, albums `(channel_id, grouped_id)`, forwards `(fwd_from_chat_id, fwd_from_msg_id)`. `dup_of` → original post; `deleted_at` keeps the text.

### Collector writes (`app/collector/store.py`)
Each function takes a connection; the caller owns the transaction.
- `upsert_posts(conn, channel_id, posts) -> int` (new rows): upsert of `Post`s on `(channel_id, msg_id)`; a repeat updates `text`, `media_kind`, `views`, `forwards`, `views_updated_at` and leaves `dup_of`, `is_ad`, `edited_at`, `deleted_at`. New rows are found via PG 18 `RETURNING id, old.id IS NULL`; only they get `is_ad` (`ads.is_ad`) and then `dedup.mark_dups` (`collector.md`). Album parts are plain rows, so an album split over two passes ends up whole.
- `advance_collected(conn, channel_id, msg_id)`: `last_collected_id = GREATEST(…)`.
- `set_channel_error(conn, channel_id, error, status=None)`: writes `error` (`None` clears), `status` only if given. Text = fixed text or class name, never an invite hash.
- `update_username(conn, channel_id, username)`: the replaced name is appended to `old_usernames` unless it is already there or only the case changed.
- `write_last_pass(conn, at, new_posts, errors)`: `state.last_pass`, `at` converted to UTC.

### Memory
- `cards (channel_id NULL = _global, text ≤ 3500, head ≤ 800, version)` — one card per channel and one `_global` (`cards_channel_uq` on `COALESCE(channel_id, 0)`). Writers check `version`.
- `card_history` — trigger `cards_history_trg` (`BEFORE UPDATE ON cards`, function `card_history_keep()`) copies the old row (`channel_id, version, text, head`) on every UPDATE.
- `topics (title, norm UNIQUE)` — `norm`: lower, ё→е, no punctuation; trigram GIN on `norm` for similar-topic lookup.
- `dossier (channel_id NULL = _global, topic_id, kind, date, text, post_id, covers_until, revoked_at)`; `kind` ∈ `entry, shift, summary, note`. `CHECK`s:
  - in a channel every non-summary row has `post_id`;
  - `covers_until` is set exactly for `summary`;
  - `note` (the reader's own words) only in `_global`.
  Index `(COALESCE(channel_id, 0), topic_id, date)`; unique `dossier_ref_uq` (003) on `(COALESCE(channel_id, 0), topic_id, post_id, kind)` where `post_id` is set: a repeated entry (channel + topic + ref + kind) is no duplicate. Reading rules and sizes: `memory.md`.
- `forecasts (channel_id, post_id NOT NULL, made_at, deadline, deadline_estimated, statement ≤ 400, status, outcome_note, outcome_url, closed_at)`; `status` ∈ `open, hit, miss, unclear`; partial index on `deadline` for open ones; unique `forecasts_post_statement_uq` (003) on `(post_id, statement)`.

### Service
- `digests (reader_id, scope, posts_count, text)` — saved digests.
- `tool_calls (at, tool, args jsonb, ms, out_chars, ok)` — every MCP call; no memory or digest texts in `args`.
- `state (key PK, value jsonb)` — tunables and service marks, see below.

## `state` keys
`app/common/state.py`: `DEFAULTS` holds every key; `get_state(conn, key)` returns the row value or the default (unknown key without a row → `KeyError`); `set_state(conn, key, value)` upserts a JSON value. The caller owns the transaction. No secrets in `state`. `tests/test_schema.py` checks that `DEFAULTS` equals the concept key list.

| Key | Default | Meaning |
|---|---|---|
| `poll_minutes` | 20 | collector pass period |
| `history_days` | 30 | history loaded for a new channel |
| `recheck_hours` | 6 | recheck period |
| `recheck_days` | 3 | how old posts are rechecked |
| `join_per_day` | 10 | joins per 24 h |
| `flood_wait_max_s` | 30 | longer FloodWait → `flood_until` |
| `flood_until` | — | ISO 8601 UTC string; collector pauses Telegram calls until then (written by `app/collector/tg.py`) |
| `request_gap_s` | 1 | min seconds between starts of two Telegram requests |
| `flood_extra_s` | 5 | added to a waited-out FloodWait and to `flood_until` |
| `flood_retries` | 2 | FloodWait retries per request before `flood_until` |
| `batch_size` | 100 | messages per history / recheck request |
| `dup_similarity` | 0.8 | trigram similarity for duplicates |
| `dup_window_days` | 7 | duplicate search window |
| `page_chars` | 40000 | max MCP response size |
| `page_per_channel` | 15 | posts per channel per page |
| `mode_chars` | `{full: 1200, brief: 300, headlines: 120}` | post text cut per mode |
| `card_max` | 3500 | card length, else `too_long` (read by `app/mcp/tools/memory_rewrite.py`) |
| `head_max` | 800 | card head length, else `too_long` (read by `memory_rewrite.py`) |
| `topic_soft` | 4500 | topic size that asks for compaction |
| `topic_max` | 6000 | topic size limit: `remember` → `topic_full`, `memory_rewrite` kind=topic → `too_long` |
| `dossier_channel_max` | 40000 | channel dossier limit |
| `topic_similar` | 0.6 | trigram `similarity` of a new topic's `norm` to an existing one at which `remember` answers `similar_topic` (read by `app/mcp/tools/remember.py`) |
| `entry_max` | 400 | max length of a `remember` entry / shift / note text, else `too_long` (read by `remember.py`) |
| `dossier_warn` | 36000 | channel dossier size above which `remember` adds `dossier_near_limit` (read by `remember.py`) |
| `forecast_min` | 5 | fewer closed (hit/miss) forecasts → the score «hit N of M» is marked as too little data (read by `app/mcp/memory_common.py` `forecast_scores`) |
| `unread_warn` | 300 | unread count warning |
| `timezone` | `Asia/Tbilisi` | display timezone |
| `last_pass` | — | collector's last pass summary `{at: ISO 8601 UTC, new_posts, errors: {channel: text}}` (written by `app/collector/store.py` `write_last_pass`) |
| `last_recheck_at` | — | ISO 8601 UTC start of the last finished recheck; due again after `recheck_hours` (written by `app/collector/recheck.py` `done`) |
| `pass_stale_min` | 60 | collector healthcheck: `last_pass` older than this (minutes) → unhealthy (read by `app/collector/health.py`) |
| `backup_pulled_at` | — | ISO 8601 UTC time of the last backup pull to the PC (written only by `ops/pull-backup.sh`, `psql` over SSH) |
| `guide` | — | rules text (JSON string) overriding `app/mcp/guide.md` when set and not empty (read by `app/mcp/tools/guide.py`; written and deleted only by `ops/guide.sh` → `app/cli/guide.py`) |

New keys follow `docs/RECIPES.md` recipe 2: add to `DEFAULTS`, the concept list and this table in the same subtask.
