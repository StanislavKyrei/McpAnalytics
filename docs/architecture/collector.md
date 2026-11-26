# Collector

Source: concept «Коллектор». On a mismatch the code (`app/collector/`) is right; fix this topic in the same subtask. `A<n>` = row of the problem registry `docs/audit/2026-11-26.md`.

One asyncio process, one Telegram account. Telethon is imported only in `app/collector/`.

## Request wrapper (`app/collector/tg.py`)
Every Telegram request goes through `await tg.call(request)`; nothing calls the client directly.

- Build per pass: `tg = await Tg.create(client, pool)` reads `request_gap_s`, `flood_wait_max_s`, `flood_extra_s`, `flood_retries`, `flood_until` from `state`; changed values apply on the next `create`. Sets `client.flood_sleep_threshold = 0` so Telethon never sleeps on its own. `sleep`, `clock` (monotonic) and `now` (UTC) are injectable for tests.
- Calls are serialized (one lock) and two request starts are at least `request_gap_s` apart (a FloodWait retry is a start too).
- FloodWait (`FloodWaitError`, `FloodPremiumWaitError`) of at most `flood_wait_max_s` → sleep `seconds + flood_extra_s` and retry, at most `flood_retries` times per request.
- Longer wait or retries used up → `flood_until = now + seconds + flood_extra_s` is committed to `state` (ISO 8601 UTC string) and `FloodStop(until)` is raised: the pass stops. While `now < flood_until` every `call` raises `FloodStop` without touching Telegram.
- Other Telegram errors pass through unchanged; `joins.py` `error_text` maps them to the fixed texts (concept «Записи в Telegram»), `poll.py` `_fail` to `CLOSED` or the class name.
- Whitelist by request class name: `READS` (`GetHistoryRequest`, `GetMessagesRequest`, `GetChannelsRequest`, `GetFullChannelRequest`, `ResolveUsernameRequest`) and `WRITES` = exactly the four of root `CLAUDE.md` Hard rule 3. Anything else → `NotAllowed`, the client is not called. A new read is added to `READS` with its use (`docs/RECIPES.md` 6); a new write is not allowed.
- Requests are never logged or put in exception texts (they may carry invite hashes); logs and `FloodStop` name only the class and seconds, `FloodStop` drops the Telethon exception context.
- Guard: `tests/test_tg.py` checks that every `*Request` name in `app/collector/` is whitelisted and that `telethon` appears nowhere else in `app/`.

## Message normalization (`app/collector/normalize.py`)
`normalize(msg) -> Post | None`; frozen dataclass `Post(msg_id, date, text, media_kind, views, forwards, fwd_from_chat_id, fwd_from_msg_id, grouped_id)` = the fields of concept «Что сохраняется».

- `None` for anything that is not a `Message` (`MessageService`, `MessageEmpty`) and for a post with blank text and no media (`None` or `MessageMediaEmpty`).
- `text` = `msg.message` (text or caption), `''` if none. `date` is converted to UTC (a naive date is taken as UTC).
- `media_kind(media)`: `MessageMediaPhoto` → `photo`, `Poll` → `poll`, `WebPage` → `webpage`; `MessageMediaDocument`: `voice` flag or voice audio attribute → `voice`, `video`/`round` flag or video attribute → `video`, audio attribute → `audio`, else `document`; any other media (geo, contact, dice, story, paid, ...) → `other`. `MEDIA_KINDS` lists the 8 values.
- Forward: only `fwd_from.from_id = PeerChannel` sets `fwd_from_chat_id` (Telegram's channel id, comparable with `channels.tg_id`) and `fwd_from_msg_id` (`channel_post`); forwards from users or hidden senders leave both `None`.

## Ads and duplicates (`app/collector/ads.py`, `app/collector/dedup.py`)
Both run inside `store.upsert_posts`, on newly inserted posts only (poll and history load alike); a repeat upsert changes neither `is_ad` nor `dup_of`.

- `is_ad(text)`: regex `AD_RE` (case-insensitive) on `erid` as a word, `#реклама`, «на правах рекламы», «партнёрский/партнерский пост», «реклама» as a whole line (punctuation or emoji around allowed). «Рынок рекламы упал» is not an ad. Reused by recheck for an edited text.
- `mark_dups(conn, post_ids)`: for each new post without `dup_of`, matches = posts it forwards or that forward it (`fwd_from_chat_id` = channel `tg_id`, `fwd_from_msg_id` = `msg_id`; a source channel or post not in the DB → no forward match) plus reprints: other channel, `|date diff| <= dup_window_days`, both texts at least `MIN_CHARS` = 200 (concept number, not a `state` key) after normalization, `similarity(norm, norm) >= dup_similarity` (pg_trgm).
- Normalization (SQL `_norm`): links (`http(s)://`, `www.`, `t.me/`) and hashtags removed, emoji (`EMOJI` ranges) removed, whitespace collapsed; punctuation and case are ignored by pg_trgm itself.
- Matches are resolved to their originals (`COALESCE(dup_of, id)`); the earliest (`date`, `id`) of those and the new post becomes the original and every other one of them, with their duplicates, gets `dup_of` = it. So `dup_of` never chains, and a forward or reprint collected before its source is re-pointed when the source arrives.
- Cost: the reprint check normalizes and compares every post of the window (no index use: `posts_trgm_idx` is on the raw text), inside the batch transaction (A5); `MERGE` has no index on `dup_of` (A6).

## Login (`app/collector/login.py`, `ops/login.sh`)
`ops/login.sh` = `docker compose run --rm collector python -m app.collector.login`, run by the author in a terminal on the server.

- Needs `TG_API_ID` and `TG_API_HASH` and the directory `/session` (volume mounted only into the collector); otherwise one `ERROR:` line, exit 1.
- Session file `SESSION = /session/tg.session`, created under umask 077 and chmod 600 afterwards (also after a failed login).
- Auth calls (send code, sign in, 2FA) are made by Telethon's `client.start()`, not through `Tg`: they touch only the account's own session, never a channel, and no `*Request` is named in the code. Already logged in → nothing is asked.
- Phone via `input`, code and 2FA password via `getpass` (no echo). An error prints `ERROR: login failed (<ClassName>)` only; exception texts are never printed.

## Poll loop (`app/collector/poll.py`, `python -m app.collector`)
Start (`main`): one autocommit connection takes `pg_advisory_lock(7302)` (a second collector blocks there) → waits until `migrate.pending()` is empty (checks every `MIGRATIONS_WAIT_S` = 5 s; `mcp` applies them) → no `TG_API_ID`/`TG_API_HASH` or no session file `/session/tg.session` → one warning line, then rechecks the session file every `poll_minutes` (never asks for a login; env changes need a restart) → `LISTEN channel_changed` on the lock connection → `TelegramClient(..., receive_updates=False)` (no update loop, so no calls outside `Tg`), `connect()` → `serve`.

- `serve(client, pool, listen, joins=, ping=, now=, passes=None, **tg_kw)`: per pass a new `Tg.create` (fresh `state` limits), `run_pass`, then `wait_notify(listen, poll_minutes * 60)`: a `NOTIFY channel_changed` wakes it early; queued extra notifies are drained.
- `run_pass(tg, pool, joins=, ping=, now=) -> bool`: `now < flood_until` → skipped (returns False; no Telegram call, no `last_pass`, no ping). Else `joins(tg, pool) -> {channel: error}` (default `joins.process`, below), then each `active` channel by id → `collect`. Ends with `state.last_pass` = `{at, new_posts, errors}` and `ping()`.
- `collect`: `GetHistoryRequest(offset_id=last + 1, add_offset=-batch_size, limit=batch_size, min_id=0)` = the `batch_size` messages just above `last_collected_id`; filtered `id > last` locally (Telegram may return nothing with `min_id`), sorted oldest first, `normalize`, then `upsert_posts` + `advance_collected(max raw id)` in one transaction per batch; fewer than `batch_size` new → done (this paging is checked only against `FakeClient`, A2). Success sets `last_polled_at = now()` and clears `error`. A failure keeps the committed batches: the next pass resumes from `last_collected_id`.
- Channel failure (any exception but `FloodStop`): `ChannelPrivateError`/`ChannelInvalidError` → status `error` with the fixed text «канал закрыт для аккаунта» (concept «Состояния канала»: `error` = unavailable); anything else → `error` column = exception class name, status stays `active` (retried next pass). Either way the text goes to `last_pass.errors` under the username (else title, else `#id`) and the pass goes on.
- After collecting: the recheck if due (below), on the same `active` rows minus those whose collect failed in this pass; a recheck failure is a channel failure as above.
- `FloodStop` (from `Tg`) ends the pass at once; `last_pass` is still written with what was collected, then the ping.
- Docker healthcheck `python -m app.collector.health` (`health.py`): `last_pass` younger than `pass_stale_min` or absent → exit 0, else (or no database) 1; details in `deploy.md`.
- External ping: `http_ping(HEALTHCHECK_URL)` GETs the URL in a thread (timeout `PING_TIMEOUT_S` = 10 s) after every pass that ran, even one where every channel failed or `FloodStop` hit (A8); no URL → no-op. A failure logs the exception class name only (the URL may hold a token). Tests inject a fake `ping`.

## Recheck (`app/collector/recheck.py`)
Concept «Цикл опроса» step 4: edits, deletions, views and forwards of recent posts.

- Due (`since(conn, now)`): `state.last_recheck_at` absent or at least `recheck_hours` old → returns `now - recheck_days`, else `None`.
- `recheck(tg, pool, row, start, batch, now)`: the channel's posts with `date >= start` and no `deleted_at`, by `msg_id`, `batch_size` per `channels.GetMessagesRequest(InputChannel, [InputMessageID])`; one transaction per batch.
- A returned `Message`: `views`, `forwards`, `views_updated_at = now` always; a different text → `text` overwritten (no versions kept), `edited_at = now`, `is_ad = ads.is_ad(new text)` (an ad can become clean and back). `media_kind`, `dup_of` untouched (A21). A `Message` that `normalize` drops (blank, no media) leaves the row as is.
- An asked id not returned as a `Message` (Telegram answers `MessageEmpty` for deleted ones) → `deleted_at = now`, text kept; deleted posts are not asked again.
- All channels done (failures recorded, not retried) → `done(conn, began)` writes `last_recheck_at` = the recheck's start. `FloodStop` skips it, so the next pass rechecks again (updates are idempotent).

## New and archived channels (`app/collector/joins.py`)
`process(tg, pool, now=)` is the pass's joins hook (concept «Новый канал»); returns `{channel: error text}` for `last_pass.errors`.

- Archived first (`leave_archived`): one `GetChannelsRequest` for all `archived` rows with a `tg_id`; `LeaveChannelRequest` for each the account is still in (`Channel.left` false). Stateless: a left channel costs only the read on later passes. A failed leave → `error_text` on the row's `error` and in `last_pass.errors`, status stays `archived`. A failed shared `GetChannelsRequest` → `error_text` for every archived row in `last_pass.errors` only (rows untouched, nobody left this pass).
- Then `new` and `joining` rows by id (`Joiner.enter`). Identify: `invite` → `CheckChatInviteRequest(invite_hash(invite))`, even when `tg_id` is already stored (A10) (`https://t.me/+H`, `t.me/joinchat/H`, `+H`, `H`); `ChatInviteAlready` = member; `ChatInvitePeek`/`ChatInvite` → `ImportChatInviteRequest`. Username → `ResolveUsernameRequest` the first time, `GetChannelsRequest` once `tg_id` is stored (no new lookup by name); `Channel.left` = not a member → `JoinChannelRequest`.
- Identified → `tg_id`, `access_hash`, `title`, `username` (`update_username`, old name kept) stored, status `joining` (`Joiner._save`: the only place username and title are written, A7).
- Join budget: 1 per pass, 0 if `count(joined_at > now - 24 h) >= join_per_day`. No budget → the row waits (no error) for a later pass. `joined_at = now` only on a real join (join or import).
- History: `GetHistoryRequest(offset_id=<oldest seen>, add_offset=0, limit=batch_size)` newest first; posts with `date >= now - history_days` upserted; stops at the first batch with an older post or a short batch. Then in one transaction: `last_collected_id = newest id`, `read_state.read_until_id = newest id` for every reader (forward only), status `active`, `error` cleared. An interrupted load reruns from the newest next pass (upsert, no duplicates). The same path runs after `channels resume`, so missed posts are marked read (A9).
- Failures → one of the 5 fixed texts (concept «Записи в Telegram»), status `error`: invite hash expired/invalid/empty → «инвайт истёк или неверен»; `ChannelsTooMuch`/`UserChannelsTooMuch` → «слишком много каналов»; channel private/invalid, username not occupied/invalid, no `Channel` in the answer (`NotAChannel`) → «канал закрыт для аккаунта»; anything else → «прочее»; every failure is logged with the class name. `InviteRequestSentError` → «заявка подана, ждём одобрения» with status `joining` (concept: `joining` includes waiting for approval): later passes only `CheckChatInvite` until `ChatInviteAlready`; the import is not repeated.
- `FloodStop` leaves `process` and ends the pass. Invite hashes appear only inside the two invite requests: never in logs, `error`, `last_pass` or exceptions (`tests/test_joins.py` `test_errors_are_fixed_texts_without_invite_hash`).

## Channel import (`app/cli/import_channels.py`, `ops/import-channels.sh`)
`ops/import-channels.sh channels.csv` = `docker compose exec -T mcp python -m app.cli.import_channels < channels.csv`, run by the author after `ops/login.sh` (concept «Запуск и старая система»).

- Targets (`app/common/targets.py`, shared with the collector and the `channels` tool): `parse(text) -> Target(username, invite)` accepts `@x`, `x`, `t.me/x`, `https://t.me/x` (also `telegram.me`) → `username` (4–32 chars, `[A-Za-z][A-Za-z0-9_]`, case kept) and `https://t.me/+hash`, `t.me/joinchat/hash` → `invite` = the hash only (out of `repr`). Anything else → `ValueError(BAD)` without the input text. `invite_hash(stored)` is what `joins.py` sends to `CheckChatInvite`/`ImportChatInvite`.
- CSV `target,groups,side`: header optional (UTF-8 BOM ignored), blank rows skipped, groups split by `;` (trimmed, deduplicated), empty side = none. Every row is checked first: a bad target or more than 3 columns → `ERROR line N: ...` lines, nothing written, exit 1.
- One transaction; per row `targets.add_target(conn, target, groups, side) -> (id, name, added)` (also used by `channels add`): a channel is known by `lower(username)` or the stored invite hash. Unknown → insert with status `new` and `side`; known → status untouched, `side` replaced only if given. Groups are added (`ON CONFLICT DO NOTHING`), never removed. Reruns add no duplicates.
- Anything added → `targets.NOTIFY` = `NOTIFY channel_changed` (sent at commit) wakes the collector.
- Output: `added <name>` / `exists <name>` per row, then `N added, M already known`; `<name>` = `COALESCE(username, title, '#' || id)`, never the invite. A database failure prints `ERROR: import failed (<ClassName>)` only.
