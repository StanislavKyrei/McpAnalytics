# app/collector — Telethon poll loop: joins, collection, recheck, ads and duplicates

## Purpose
The only Telegram client (`python -m app.collector`, container `collector`): joins and leaves channels, collects posts, rechecks recent ones, marks ads and duplicates, writes `state.last_pass`. Imports nothing from `app/mcp`; Telethon appears nowhere else in `app/`. Details: `docs/architecture/collector.md`.

## Files
- `tg.py` — `Tg` (`create`, `call`, `_gap`, `_stop`), `READS`, `WRITES`, `ALLOWED`, `FloodStop`, `NotAllowed`.
- `poll.py` (+ `__main__.py`) — `main` (`LOCK_ID` 7302, waits for `pending()` and the session, `LISTEN` `CHANNEL`), `serve`, `run_pass`, `collect`, `_fail` (`UNAVAILABLE`), `wait_notify`, `http_ping`; SQL `ACTIVE`, `POLLED`.
- `joins.py` — `process` = `leave_archived`, then `Joiner.enter` + `Joiner.history` per `new`/`joining` row; `error_text`, `TEXTS` (`EXPIRED`, `REQUESTED`, `TOO_MANY`, `CLOSED`, `OTHER`); SQL `PENDING`, `ARCHIVED`, `IDENTIFIED`, `JOINED_24H`, `READ_ALL`, `ACTIVATE`.
- `recheck.py` — `since` (due by `last_recheck_at`), `recheck` (`GetMessagesRequest` by id), `done`; SQL `RECENT`, `REFRESH`, `DELETED`.
- `store.py` — `upsert_posts` (`UPSERT_POST`; new rows get `is_ad`, then `mark_dups`), `advance_collected`, `set_channel_error`, `update_username`, `write_last_pass`.
- `normalize.py` — `Post`, `normalize` (Message → `Post` or `None`), `media_kind`, `MEDIA_KINDS`.
- `dedup.py` — `mark_dups`; SQL `MATCHES`, `MERGE`, `_norm` (built from `LINKS_TAGS`, `EMOJI`); `MIN_CHARS` 200. `ads.py` — `AD_RE`, `is_ad`.
- `health.py` — Docker healthcheck: `check` (`last_pass` vs `pass_stale_min`; none yet = healthy), `main`.
- `login.py` — `ops/login.sh`: `login` via Telethon `client.start()`, `SESSION` `/session/tg.session` mode 600.

## Contracts
- Pass (`run_pass`): skipped while `flood_until` → `joins.process` → `collect` per `active` row → `recheck` if due (minus channels failed this pass) → `write_last_pass` → ping. `FloodStop` ends it early; `last_pass` and ping still follow.
- Channel status in code (`CHECK` in `001_init.sql`):
  - `new`/`joining` → `joining` once identified (`IDENTIFIED`); stays `joining` with no join budget or with `REQUESTED`; → `active` after history (`ACTIVATE`); failure → `error` + a `TEXTS` text.
  - `active` → `error` (`CLOSED`) only on `UNAVAILABLE` in collect or recheck; other failures keep `active` with the class name in `error` (cleared by `POLLED`).
  - `archived`: left by `leave_archived`, status kept. `paused`, `archived` and `resume` (`error`/`archived` → `new`) come only from `app/mcp/tools/channels.py` `MOVES`.
- `state.last_pass` `{at, new_posts, errors}` and `flood_until` (ISO UTC) are read by `health.check` and `app/mcp/tools/status.py`; `channels.error` texts are shown by `status` and `channels`.
- `CHANNEL` = `app/common/targets.py` `NOTIFY` (sent by `channels` on → `new` and by the CSV import); lock 7302 = one collector.
- `posts`: key (`channel_id`, `msg_id`); `dup_of` points at a post with `dup_of IS NULL` (no chains; `DUP_HIDDEN` relies on it).

## Invariants
- Hard rule 3: `Tg.call` checks `ALLOWED` by class name (`NotAllowed`); guards `tests/test_tg.py` `test_whitelist` (`WRITES` = the four) and `test_guard_collector_requests` (every `*Request` in `app/collector/` allowed, no `telethon` elsewhere in `app/`). FloodWait ≤ `flood_wait_max_s` retried, else `flood_until` + `FloodStop`; `flood_sleep_threshold = 0`, `receive_updates=False`.
- Hard rule 3, invites: `invite_hash` only inside the two invite requests; `error`, logs and `last_pass` get `error_text` texts or class names; `tg.py` never logs requests.
- Hard rule 6: `UPSERT_POST` on conflict; `advance_collected` and `READ_ALL` use `GREATEST`. Hard rule 9: `normalize` `_utc`; `write_last_pass`, `done` store ISO UTC.
- One failing channel never stops the pass: `_fail`, the loop in `process`, `leave_archived`. Foreign errors → class name only (`_fail`, `http_ping`, `health.main`, `login`).
- Tunables come from `state` (who reads what: `app/common/CLAUDE.md`); `MIN_CHARS`, `MIGRATIONS_WAIT_S`, `PING_TIMEOUT_S` and one join per pass are code constants.

## How to change
- Telegram call: recipe 6; sample `leave_archived` + `tests/test_joins.py` `test_archived_channels_are_left_once` (handlers class `Telegram`, `tests/fakes.py` `FakeClient`). A read → `READS`; no new write.
- Channel status: recipe 5; sample `set_channel_error` + `tests/test_store.py` `test_set_channel_error`; also `MOVES` and every `status = '…'` / `status IN` in `app/`.
- Collection: `collect` + `tests/test_poll.py` `test_pass_collects_oldest_first_in_batches`; duplicates: `mark_dups` + `tests/test_ads_dedup.py` `test_reprint_gets_dup_of_earliest`.
- Run `tests/test_tg.py`, `test_poll.py`, `test_joins.py`, `test_store.py`, `test_recheck.py`, `test_ads_dedup.py`, `test_normalize.py` (also `login`), `test_collector_health.py`.

## Traps
- Each `async with pool.connection()` block is one transaction committed at exit: a batch = `upsert_posts` + `advance_collected`; history ends with `advance_collected` + `READ_ALL` + `ACTIVATE` in one. `store` functions never commit.
- `tg.call` runs outside `pool.connection()` blocks; `Tg._stop` commits `flood_until` on its own connection.
- Every `except Exception` around Telegram calls has `except FloodStop: raise` first; without it a flood becomes a channel error and the pass goes on.
- The guard test sees only `*Request` names: client methods (`get_messages`, `iter_messages`) would bypass `Tg` unnoticed; `login.py` `client.start()` is the one allowed exception.
- `mark_dups` runs in the batch transaction for new rows only; a repeat upsert or `REFRESH` never recomputes `dup_of`. `UPSERT_POST` needs PostgreSQL 18 (`old` in `RETURNING`).
- `_norm` is pasted into SQL by f-string: a `'` in `LINKS_TAGS` or `EMOJI` breaks `MATCHES`.
- `Tg.create` runs per pass: changed `state` limits apply from the next pass. Username and title are written only by `Joiner._save`.
- `channels archive` sends no `NOTIFY`: leaving waits for the next pass. A pass skipped by `flood_until` writes no `last_pass` and sends no ping.

## Known issues
- A2 `GetHistoryRequest` semantics are set only by `FakeClient`
- A5 reprint check rescans ±7 days of posts per post
- A6 `MERGE` reads all `posts`: no index on `dup_of`
- A7 username and title updated only at join
- A8 pass where every channel failed still pings green
- A9 `resume` marks missed posts read via `READ_ALL`
- A10 kept invite checked first; expired one errors joined channel
- A19 post text can make the collector join or leave
- A21 poll text and hidden links lost; edits keep `dup_of`
- N2 one failed membership check blocks leaving every archived channel
