# db/migrations — forward-only SQL schema files, applied by `app/common/migrate.py`

## Purpose
The only place the schema changes (Hard rule 7). Plain SQL, one file per change; `state` defaults are not inserted here (`app/common/state.py` `DEFAULTS`). What each file adds and what each table means: `docs/architecture/database.md`.

## Files
`001_init.sql` (all tables, `pg_trgm`, card history trigger, `readers (1, 'owner')`) · `002_collector.sql` · `003_memory.sql` · `004_subscription.sql` · `005_review_fixes.sql` (integrity, `posts.norm`) · `006_dossier_text_dedup.sql` · `007_tg_read_marks.sql` · `008_oauth.sql` (OAuth tables, `tool_calls.client_id`, `subject`) · `009_oauth_review_fixes.sql` (`tool_calls.writes`, `oauth_authz_requests.subject`).

## Contracts
- Name `NNN_name.sql`; next number = highest + 1. The runner creates `schema_migrations` itself and records each version once; advisory lock 7301; each file with its row in one transaction. Runs on `mcp` start and by `python -m app.common.migrate`; the collector waits while any is pending; tests build their template DB from these files.
- Names and keys the code depends on (renaming one breaks it):
  - `UNIQUE (channel_id, msg_id)` on `posts` — the collector upsert and the per-channel `LATERAL` reads; `read_state` PK — `ADVANCE`, `READ_ALL`; `topics.norm` UNIQUE — `remember` `ON CONFLICT (norm)`.
  - `channels_tg_id_key` — `app/collector/joins.py` `TG_ID_KEY` detects a duplicate channel by this constraint name (N23); `channels_username_uq` on `lower(username)` — `targets.FIND`, `refs.BY_USERNAME`; `channels_invite_uq` — one row per invite; `channels.status` `CHECK` — recipe 5.
  - `cards_channel_uq` on `COALESCE(channel_id, 0)` — card key 0 = `_global`; `cards_history_trg` — card versions for `memory_rewrite` and `card-restore`.
  - `dossier_ref_text_uq` (006), `dossier_note_uq`, `forecasts_post_statement_uq` — `ON CONFLICT DO NOTHING` in `remember`, `DROP_REPEATS` in `topic-merge`.
  - Indexes asserted by `tests/test_query_plans.py`: `posts_tsv_idx`, `posts_trgm_idx` (`search`), `posts_ch_date_idx`, `posts_grouped_idx`, `posts_dup_idx`, `posts_norm_trgm_idx` (`dedup.MATCHES`).
  - OAuth (008): `*_hash` primary keys of `oauth_authz_requests`, `oauth_codes`, `oauth_tokens` (sha256 hex only, never the value); their `client_id` `ON DELETE CASCADE` (client eviction); `oauth_tokens_family_idx`, `oauth_tokens_code_idx` (family and code revocation); `tool_calls_subject_at_idx` (write-limit count).
  - `posts.norm` (generated, 005) is the only definition of the normalization (`tests/test_schema.py` `test_posts_norm`): changing it is a new migration.
- Each length limit has one source: card `text`/`head` only `state` (`card_max`, `head_max`; no DB `CHECK` since 005), `dossier.text` only `state.entry_max`, `forecasts.statement` ≤ 400 a DB `CHECK` mirrored by `remember.STATEMENT_MAX`.
- Hard rule 5 in the DB: `dossier` `CHECK` (a channel row other than `summary` needs `post_id`) and `dossier_post_channel_fk`, `forecasts_post_channel_fk` (the post is of that channel; `_global` skips it). Hard rule 6: `read_state_forward_trg` keeps `read_until_id` at `GREATEST(OLD, NEW)`, silently. Hard rule 9: time columns are `timestamptz`; `date` columns hold days in `state.timezone`.

## Traps
- Never edit an applied file: the runner stores no checksum, so the server keeps the old schema while tests run the edited one. Comments too: the `005` comment naming `dedup.py _norm` is stale and stays (N47). Guard: `bash ci/static.sh <BASE>` (CI passes the PR base / previous `main`) fails on any `.sql` here deleted, modified, renamed or retyped since BASE, and on an added file not named `NNN_name.sql` or numbered ≤ the highest at BASE.
- No `BEGIN`/`COMMIT` in a file (plpgsql `BEGIN … END` inside `$$` is fine); `CREATE INDEX CONCURRENTLY` cannot run in the runner's transaction, a plain `CREATE INDEX` blocks writes while it builds.
- A file not named `NNN_name.sql` is silently skipped; a duplicate number raises `ValueError`.
- Test fixtures must obey 005: a closed forecast needs `closed_at`, a channel's dossier row or forecast a post of that channel.

## How to change and test
- Recipes 1 (table or column), 5 (channel status), 7 (memory limit), 8 (index). Sample: `003_memory.sql` + `tests/test_schema.py` `test_cards_checks_unique_and_history`.
- Update `docs/architecture/database.md` in the same change; run `tests/test_schema.py`, `tests/test_migrate.py`, then the full suite.

## Known issues
- A21 `tsv` has no Ukrainian configuration.
- A23 `tool_calls`, `digests` grow without cleanup.
- N47 stale comment in `005_review_fixes.sql`.
