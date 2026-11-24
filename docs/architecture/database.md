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

## Tables
- `channels` — one row per source. `status` ∈ `new, joining, active, paused, archived, error` (`CHECK`); `username` unique case-insensitively (`channels_username_uq` on `lower(username)`, NULLs allowed); `tg_id` unique. `invite` is a secret: never returned by MCP, never logged. `last_collected_id` only grows.
- `channel_groups (channel_id, grp)` — group membership, PK on both.
- `readers (id, name)` — one row `(1, 'owner')` inserted by `001`.
- `read_state (reader_id, channel_id, read_until_id)` — read mark; `read_until_id` only moves forward.
- `posts` — natural key `UNIQUE (channel_id, msg_id)` (upsert target). `tsv` is generated: `to_tsvector('russian', text) || to_tsvector('english', text)`, recomputed on every text change. Indexes: `tsv` GIN, `text` trigram GIN, `(channel_id, date)`, albums `(channel_id, grouped_id)`, forwards `(fwd_from_chat_id, fwd_from_msg_id)`. `dup_of` → original post; `deleted_at` keeps the text.

### Memory
- `cards (channel_id NULL = _global, text ≤ 3500, head ≤ 800, version)` — one card per channel and one `_global` (`cards_channel_uq` on `COALESCE(channel_id, 0)`). Writers check `version`.
- `card_history` — trigger `cards_history_trg` (`BEFORE UPDATE ON cards`, function `card_history_keep()`) copies the old row (`channel_id, version, text, head`) on every UPDATE.
- `topics (title, norm UNIQUE)` — `norm`: lower, ё→е, no punctuation; trigram GIN on `norm` for similar-topic lookup.
- `dossier (channel_id NULL = _global, topic_id, kind, date, text, post_id, covers_until, revoked_at)`; `kind` ∈ `entry, shift, summary, note`. `CHECK`s:
  - in a channel every non-summary row has `post_id`;
  - `covers_until` is set exactly for `summary`;
  - `note` (the reader's own words) only in `_global`.
  Index `(COALESCE(channel_id, 0), topic_id, date)`.
- `forecasts (channel_id, post_id NOT NULL, made_at, deadline, deadline_estimated, statement ≤ 400, status, outcome_note, outcome_url, closed_at)`; `status` ∈ `open, hit, miss, unclear`; partial index on `deadline` for open ones.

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
| `flood_until` | — | collector pauses Telegram calls until then |
| `dup_similarity` | 0.8 | trigram similarity for duplicates |
| `dup_window_days` | 7 | duplicate search window |
| `page_chars` | 40000 | max MCP response size |
| `page_per_channel` | 15 | posts per channel per page |
| `mode_chars` | `{full: 1200, brief: 300, headlines: 120}` | post text cut per mode |
| `card_max` | 3500 | card length |
| `head_max` | 800 | card head length |
| `topic_soft` | 4500 | topic size that asks for compaction |
| `topic_max` | 6000 | topic size limit |
| `dossier_channel_max` | 40000 | channel dossier limit |
| `unread_warn` | 300 | unread count warning |
| `timezone` | `Asia/Tbilisi` | display timezone |
| `last_pass` | — | collector's last pass summary (written by the collector) |
| `backup_pulled_at` | — | last backup pull (written by `ops/pull-backup.sh`) |
| `guide` | — | rules text overriding `app/mcp/guide.md` when set |

New keys follow `docs/RECIPES.md` recipe 2: add to `DEFAULTS`, the concept list and this table in the same subtask.
