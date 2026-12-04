# db/migrations — forward-only SQL schema files, applied by `app/common/migrate.py`

## Purpose
The only place the schema changes (Hard rule 7). Plain SQL, one file per change; `state` defaults are not inserted here (they live in `app/common/state.py` `DEFAULTS`). Table meanings: `docs/architecture/database.md`; source SQL: concept «База данных».

## Files
- `001_init.sql` — concept SQL: `pg_trgm`; `channels`, `channel_groups`, `readers`, `read_state`, `posts` (generated `tsv`; `posts_tsv_idx`, `posts_trgm_idx`, `posts_ch_date_idx`, `posts_grouped_idx`, `posts_fwd_idx`), `cards`, `card_history`, `topics`, `dossier`, `forecasts`, `digests`, `tool_calls`, `state`; trigger `cards_history_trg` (`card_history_keep`); row `readers (1, 'owner')`.
- `002_collector.sql` — `channels.joined_at` (rolling 24 h join limit), `channels.old_usernames` (old refs keep resolving).
- `003_memory.sql` — unique `dossier_ref_uq`, `forecasts_post_statement_uq`: repeated memory items insert nothing.
- `004_subscription.sql` — `channels.member` (account is in the channel, default `false`; set `true` for existing `active`/`paused`), `channels.history_days` (`CHECK 1–365`, NULL = `state.history_days`).
- `005_review_fixes.sql` — integrity in the schema (N26): `posts_channel_post_uq` `UNIQUE (channel_id, id)`, `posts_dup_of_check` (`dup_of <> id`), `posts_dup_idx` (`dup_of`, partial); generated `posts.norm` (text without links, hashtags, emoji) + `posts_norm_trgm_idx` (A5); `dossier_post_channel_fk`, `forecasts_post_channel_fk` (`(channel_id, post_id)` → `posts (channel_id, id)`); `forecasts_closed_check` (`open` ⇔ no `closed_at`); `dossier_note_uq` (`topic_id, text` of notes); `channels_invite_uq`; drops `cards_text_check`, `cards_head_check` (A15); trigger `read_state_forward_trg` (`read_state_forward()`: `read_until_id` never decreases).
- `006_dossier_text_dedup.sql` — drops `dossier_ref_uq`; unique `dossier_ref_text_uq` on `(COALESCE(channel_id, 0), topic_id, post_id, md5(text))` where `post_id` is set: one post in a topic takes rows with different texts; the same text, whatever the `kind`, is a repeat.
- `007_tg_read_marks.sql` — `channels.tg_read_id bigint NOT NULL DEFAULT 0`: the read mark of reader 1 already sent to Telegram (`app/collector/readmarks.py`); only grows (`GREATEST` in `SENT`).

## Contracts
- Name `NNN_name.sql` (`migrate.NAME`); next number = highest + 1. The runner records `version` + file name in `schema_migrations`, which it creates itself (`CREATE_TABLE`), not a file.
- `migrate.migrate`: advisory lock 7301, files in number order, each file plus its `schema_migrations` row in one transaction. Runs on `mcp` start (`app/mcp/__main__.py`) and by `python -m app.common.migrate`; the collector waits while `pending()` is not empty; tests migrate their template DB with these files (`tests/conftest.py`).
- Code depends on these names and keys:
  - `UNIQUE (channel_id, msg_id)` — `app/collector/store.py` upsert; `read_state` PK — `ADVANCE`, `READ_ALL` upserts; `topics.norm` UNIQUE — `remember` `ON CONFLICT (norm)`.
  - `channels_username_uq` on `lower(username)` — `targets.FIND`, `refs.BY_USERNAME`; `channels.status` `CHECK` — collector transitions and `channels` `MOVES` (recipe 5).
  - `cards_channel_uq` on `COALESCE(channel_id, 0)` — card key 0 = `_global` in `memory_read`, `memory_rewrite`, `app/cli/memory.py`; `cards_history_trg` — card versions for `memory_rewrite` and `card-restore`.
  - `dossier_ref_text_uq` (006), `forecasts_post_statement_uq` — `ON CONFLICT DO NOTHING` in `remember`; `DROP_REPEATS` in `topic-merge`. `dossier_note_uq` — the same note text in a topic is stored once (a repeat raises `UniqueViolation`).
  - `posts.norm` + `posts_norm_trgm_idx` — `app/collector/dedup.py` `MATCHES` (reprints, `%`); the column is the only definition of the normalization (literal emoji characters; values fixed by `tests/test_schema.py` `test_posts_norm`): a change is a new migration.
- Each length limit has one source: card `text`/`head` only `state.card_max`/`head_max` (`memory_rewrite._card`; no DB `CHECK` since `005`), `dossier.text` only `state.entry_max` (`remember`), `forecasts.statement` ≤ 400 a DB `CHECK` mirrored by the constant `remember.STATEMENT_MAX`.

## Invariants
- Hard rule 7: forward-only, one transaction each (the runner's `conn.transaction()`); a failing file rolls back whole, earlier ones stay.
- Hard rule 5 in the DB = `dossier` `CHECK` (a channel row other than `summary` needs `post_id`) and `dossier_post_channel_fk`, `forecasts_post_channel_fk` (the post is of that channel; `channel_id` NULL = `_global` skips the check, MATCH SIMPLE); the code checks first for a readable error (`remember._post`). `note` only in `_global`, `covers_until` exactly for `summary` (`CHECK`).
- Hard rule 6 in the DB: `read_state_forward_trg` keeps `read_until_id` at `GREATEST(OLD, NEW)` on every UPDATE (incl. `ON CONFLICT DO UPDATE`); a lower value is silently ignored, not an error.
- Hard rule 9: every time column is `timestamptz`; `date` columns hold days in `state.timezone` (`remember` converts).

## How to change
- Recipe 1 (table or column), recipe 7 (memory limit: one source, `state` key or `CHECK`), recipe 5 (channel status), recipe 8 (index). Sample: `003_memory.sql` + `tests/test_schema.py` `test_cards_checks_unique_and_history` (each `CHECK` and unique index asserted).
- Update `docs/architecture/database.md` (file table and tables) in the same subtask; run `tests/test_schema.py`, `tests/test_migrate.py`, then the full suite (every test DB is migrated from these files).

## Traps
- Never edit an applied file: the runner stores no checksum, so the server keeps the old schema while tests (fresh template) run the edited one.
- No `BEGIN`/`COMMIT` in a file (plpgsql `BEGIN … END` inside `$$` is fine); `CREATE INDEX CONCURRENTLY` cannot run inside the runner's transaction, a plain `CREATE INDEX` blocks writes to the table while it builds.
- A file not matching `NNN_name.sql` is silently skipped; a duplicate number makes `files` raise `ValueError`.
- Test fixtures must obey `005`: a closed forecast needs `closed_at`, a channel's dossier row or forecast a post of that channel.

## Known issues
- A21 `tsv` has no Ukrainian configuration
- A23 `tool_calls`, `digests` grow without cleanup
