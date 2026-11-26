# db/migrations — forward-only SQL schema files, applied by `app/common/migrate.py`

## Purpose
The only place the schema changes (Hard rule 7). Plain SQL, one file per change; `state` defaults are not inserted here (they live in `app/common/state.py` `DEFAULTS`). Table meanings: `docs/architecture/database.md`; source SQL: concept «База данных».

## Files
- `001_init.sql` — concept SQL: `pg_trgm`; `channels`, `channel_groups`, `readers`, `read_state`, `posts` (generated `tsv`; `posts_tsv_idx`, `posts_trgm_idx`, `posts_ch_date_idx`, `posts_grouped_idx`, `posts_fwd_idx`), `cards`, `card_history`, `topics`, `dossier`, `forecasts`, `digests`, `tool_calls`, `state`; trigger `cards_history_trg` (`card_history_keep`); row `readers (1, 'owner')`.
- `002_collector.sql` — `channels.joined_at` (rolling 24 h join limit), `channels.old_usernames` (old refs keep resolving).
- `003_memory.sql` — unique `dossier_ref_uq`, `forecasts_post_statement_uq`: repeated memory items insert nothing.
- `004_subscription.sql` — `channels.member` (account is in the channel, default `false`; set `true` for existing `active`/`paused`), `channels.history_days` (`CHECK 1–365`, NULL = `state.history_days`).

## Contracts
- Name `NNN_name.sql` (`migrate.NAME`); next number = highest + 1. The runner records `version` + file name in `schema_migrations`, which it creates itself (`CREATE_TABLE`), not a file.
- `migrate.migrate`: advisory lock 7301, files in number order, each file plus its `schema_migrations` row in one transaction. Runs on `mcp` start (`app/mcp/__main__.py`) and by `python -m app.common.migrate`; the collector waits while `pending()` is not empty; tests migrate their template DB with these files (`tests/conftest.py`).
- Code depends on these names and keys:
  - `UNIQUE (channel_id, msg_id)` — `app/collector/store.py` upsert; `read_state` PK — `ADVANCE`, `READ_ALL` upserts; `topics.norm` UNIQUE — `remember` `ON CONFLICT (norm)`.
  - `channels_username_uq` on `lower(username)` — `targets.FIND`, `refs.BY_USERNAME`; `channels.status` `CHECK` — collector transitions and `channels` `MOVES` (recipe 5).
  - `cards_channel_uq` on `COALESCE(channel_id, 0)` — card key 0 = `_global` in `memory_read`, `memory_rewrite`, `app/cli/memory.py`; `cards_history_trg` — card versions for `memory_rewrite` and `card-restore`.
  - `dossier_ref_uq`, `forecasts_post_statement_uq` — `ON CONFLICT DO NOTHING` in `remember`; `DROP_REPEATS` in `topic-merge`.
- Hard `CHECK` limits repeat code limits (A15): `cards.text` ≤ 3500 ↔ `state.card_max`, `cards.head` ≤ 800 ↔ `state.head_max` (both checked by `memory_rewrite._card`), `forecasts.statement` ≤ 400 ↔ `remember.STATEMENT_MAX` (a constant, not a `state` key). `dossier.text` has no `CHECK`: `state.entry_max` is checked only in `remember`.

## Invariants
- Hard rule 7: forward-only, one transaction each (the runner's `conn.transaction()`); a failing file rolls back whole, earlier ones stay.
- Hard rule 5 in the DB = only `dossier` `CHECK` (a channel row other than `summary` needs `post_id`) and `REFERENCES posts`; that the post belongs to the channel is checked in code (`remember._post`). `note` only in `_global`, `covers_until` exactly for `summary` (`CHECK`).
- Hard rule 9: every time column is `timestamptz`; `date` columns hold days in `state.timezone` (`remember` converts).

## How to change
- Recipe 1 (table or column), recipe 7 (memory limit: `CHECK` + `state` key), recipe 5 (channel status), recipe 8 (index). Sample: `003_memory.sql` + `tests/test_schema.py` `test_cards_checks_unique_and_history` (each `CHECK` and unique index asserted).
- Update `docs/architecture/database.md` (file table and tables) in the same subtask; run `tests/test_schema.py`, `tests/test_migrate.py`, then the full suite (every test DB is migrated from these files).

## Traps
- Never edit an applied file: the runner stores no checksum, so the server keeps the old schema while tests (fresh template) run the edited one.
- No `BEGIN`/`COMMIT` in a file (plpgsql `BEGIN … END` inside `$$` is fine); `CREATE INDEX CONCURRENTLY` cannot run inside the runner's transaction, a plain `CREATE INDEX` blocks writes to the table while it builds.
- A file not matching `NNN_name.sql` is silently skipped; a duplicate number makes `files` raise `ValueError`.
- Raising `card_max`/`head_max` above the `CHECK` needs a migration, else the write fails inside `logged` (A15).

## Known issues
- A4 `posts_tsv_idx`, `posts_trgm_idx` unused by `SEARCH`
- A5 no index for normalized-text duplicate candidates
- A6 no index on `posts.dup_of`
- A15 `CHECK` 3500/800 duplicate `card_max`/`head_max`
- A17 DB checks `post_id` presence, not the post's channel
- A21 `tsv` has no Ukrainian configuration
- A23 `tool_calls`, `digests` grow without cleanup
