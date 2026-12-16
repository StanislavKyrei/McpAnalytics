# app/collector — Telethon poll loop: joins, collection, read marks, recheck, ads and duplicates

## Purpose
The only Telegram client (`python -m app.collector`, container `collector`): joins and leaves channels, collects posts, sends reader 1's read marks to Telegram, rechecks recent posts, marks ads and duplicates, writes `state.last_pass`. Imports nothing from `app/mcp`; Telethon appears nowhere else in `app/`. Pass order, membership, join order and status moves: `docs/architecture/collector.md`.

## Files
- `tg.py` — `Tg.create` / `Tg.call`: the request wrapper (whitelist `READS`, `WRITES`, `ALLOWED`; pauses; FloodWait → `FloodStop` / `JoinFloodStop`).
- `__main__.py` — entry point; a crash logs class and frames only (`trace`, N25), exit 1.
- `poll.py` — `main` (lock 7302, waits for migrations and the session, `LISTEN`), `run_pass`, `collect`, `_fail`, `http_ping`.
- `joins.py` — `process`: `leave_archived`, then `Joiner.enter` + `Joiner.history` per `new`/`joining` row; failure texts `TEXTS`, `DUPLICATE`.
- `readmarks.py` — `sync`: `read_until_id` of reader `OWNER` (1) ahead of `channels.tg_read_id` → `channels.ReadHistoryRequest`.
- `recheck.py` — `check_channels` (`GetChannelsRequest`, A7) and `recheck` (recent posts by id) once per `recheck_hours`.
- `store.py` — `upsert_posts`, `advance_collected`, `set_channel_error`, `update_username`, `write_last_pass`.
- `normalize.py` — Telethon `Message` → `Post` (rich posts → plain text with `[photo]`-style labels).
- `dedup.py` — `mark_dups` (reprints by `posts.norm`, `MIN_CHARS` 200); `ads.py` — `AD_RE`, `is_ad`.
- `health.py` — Docker healthcheck from `state.last_pass`; `login.py` — `ops/login.sh`, session file mode 600.

## Contracts
- Hard rule 3: `Tg.call` checks the request class name against `ALLOWED` (`NotAllowed`); `WRITES` = `JOIN_WRITES` + `ReadHistoryRequest`, five in all (`tests/test_tg.py` `test_whitelist`); `test_guard_collector_requests`: every `*Request` in `app/collector/` allowed, no `telethon` elsewhere in `app/`. FloodWait ≤ `flood_wait_max_s` is waited; longer → `JOIN_AREA` (join writes + `ResolveUsernameRequest`) sets `join_flood_until` and raises `JoinFloodStop`, others set `flood_until` and raise `FloodStop`.
- Invite hashes only inside the two invite requests; `channels.error`, logs and `last_pass` get `TEXTS` texts or class names; `tg.py` never logs requests.
- `state.flood_until` / `join_flood_until` are written only by `Tg._stop` and read by `Tg.create` and `app/mcp/tools/status.py` (`channels` shows `join_flood_until`); `health.check` reads only `last_pass` (`{at, new_posts, errors}`, plus `fatal` and `net` on a failed pass).
- `CHANNEL` (`channel_changed`) = `app/common/targets.py` `NOTIFY`, sent by `channels add` / `resume`, the CSV import and `app/cli/refetch.py`; lock 7302 = one collector.
- Status moves made here: `new`/`joining` → `joining` → `active`, → `error` on final failures; `active` → `error` on a closed channel, → `joining` when the account left. `pause`, `archive`, `resume` come only from `app/mcp/tools/channels.py` (`MOVES`, `_move`: `resume` makes `paused` → `active`, a `paused` non-member, `error`, `archived` → `new`).
- `posts`: key (`channel_id`, `msg_id`); `dup_of` points at a post with `dup_of IS NULL` (no chains; `status.DUP_HIDDEN` relies on it).
- Hard rule 6: `UPSERT_POST` on conflict; `advance_collected`, `READ_ALL`, `readmarks.SENT` use `GREATEST`. Hard rule 9: `normalize._utc`; `last_pass` and `last_recheck_at` are ISO UTC.
- One failing channel never stops the pass (`_fail`, the loops in `process`, `leave_archived`, `sync`); foreign errors → class name only.

## Traps
- Two different `OWNER`s: `joins.OWNER` is SQL (the row holding a `tg_id`), `readmarks.OWNER` is reader id 1.
- Each `async with pool.connection()` block is one transaction; `store` functions never commit. `check_channels` gives each channel a savepoint, so a username clash rolls back that row only (N11).
- `tg.call` runs outside `pool.connection()` blocks; `Tg._stop` commits on its own connection.
- Every `except Exception` around Telegram calls has `except FloodStop: raise` first (and `except JoinFloodStop` around join-area calls); otherwise a flood becomes a channel error.
- The guard test sees only `*Request` names: client methods (`get_messages`, `iter_messages`) would bypass `Tg` unnoticed; `login.py` `client.start()` is the one allowed exception.
- `mark_dups` runs in the batch transaction for new rows only: a repeat upsert or `REFRESH` never recomputes `dup_of`. `THRESHOLD` is `SET LOCAL`: outside a transaction `%` would use the default 0.3. The normalization lives only in the generated `posts.norm` (`005`): changing it is a migration. `UPSERT_POST` needs PostgreSQL 18 (`old` in `RETURNING`).
- `Tg.create` runs per pass: changed `state` limits apply from the next pass. `channels archive` sends no `NOTIFY`: leaving waits for the next pass. A pass skipped by `flood_until` writes no `last_pass` and sends no ping.

## How to change and test
- Telegram call: recipe 6; sample `leave_archived` + `tests/test_joins.py` `test_archived_channels_are_left_once` (`tests/fakes.py` `FakeClient`). A read → `READS`; no new write.
- Channel status: recipe 5. Collection: `collect` + `tests/test_poll.py` `test_pass_collects_oldest_first_in_batches`. Duplicates: `tests/test_ads_dedup.py` `test_reprint_gets_dup_of_earliest`.
- Tests: `tests/test_tg.py`, `test_poll.py`, `test_readmarks.py`, `test_joins.py`, `test_store.py`, `test_recheck.py`, `test_ads_dedup.py`, `test_normalize.py`, `test_collector_health.py`, `test_collector_main.py`.

## Known issues
- A2 `GetHistoryRequest` semantics are set only by `FakeClient`.
- A19 a post text can make the chat ask the collector to join or leave.
- A21 poll text and hidden links lost; edits keep `dup_of`.
