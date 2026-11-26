# P4 — исправления перед запуском (prod-fixes)
Ветка: task/P4-prod-fixes

## Цель
Закрыть находки внешнего аудита кода P3 (коммит `cad367a`, 26.11.2026) до запуска: пункт 1 — обязательный до запуска, пункты 2–3 — желательные. Решения заданы запросом и не пересматриваются; противоречие с кодом, концепцией или CLAUDE.md → вопрос автору, не своё решение.

## Контекст
- Корневой `CLAUDE.md` (Hard rules 3, 6, 8; инварианты), `app/collector/CLAUDE.md`, `app/mcp/CLAUDE.md`, `tests/CLAUDE.md`, `ops/CLAUDE.md`, `docs/RECIPES.md` (пункты 2, 4, 5, 6).
- `docs/spec/concept-v2.md`: «Состояния канала», «Цикл опроса», «`status`», «`fetch_new`», «`mark_read`», «`memory_read`», «Ключи `state`».
- Реестр `docs/audit/2026-11-26.md` (A1–A28, N1–N7); темы `docs/architecture/collector.md`, `mcp-tools.md`, `database.md`, `deploy.md`.
- Ключевые файлы: `app/mcp/tools/status.py` (`UNREAD`, `DUP_HIDDEN`, `_head`), `fetch_new.py` (`FRESH`), `channels.py` (`LIST`), `mark_read.py` (`ADVANCE`), `memory_read.py` (`render`), `app/mcp/calllog.py`; `app/collector/poll.py` (`run_pass`), `joins.py` (`process`, `leave_archived`), `recheck.py` (`check_channels`), `tg.py` (`READS`), `store.py` (`write_last_pass`), `health.py`; `ops/login.sh`; `tests/fakes.py`.

## Общие решения
- **READABLE** (N8, N12): в `app/mcp/tools/status.py` константа `READABLE = "c.status IN ('active', 'error')"` (алиас `c`, вставляется f-строкой, как `NAME`). Применяется: `status.UNREAD` (вместо `NOT IN ('paused','archived')`), `fetch_new.FRESH` (`marks`), подзапрос unread в `channels.LIST`, ветка `before_date` в `mark_read.ADVANCE` (присоединить `channels c`), `DUP_HIDDEN` (канал оригинала: `JOIN channels c ON c.id = o.channel_id AND {READABLE}` внутри `EXISTS` — алиас `c` там намеренно затеняет внешний). Ветка курсора в `ADVANCE` не фильтруется.
- **Проба авторизации** (N9): `GetUsersRequest(id=[InputUserSelf()])` (`telethon.tl.functions.users`, `telethon.tl.types`) через `tg.call`; `"GetUsersRequest"` в `tg.READS`. `tests/fakes.py` `FakeClient` по умолчанию отвечает на `GetUsersRequest` (список с одним пользователем-заглушкой), `handlers` переопределяют.
- **`state.last_pass`**: обычный проход — `{at, new_posts, errors}` как сейчас; проваленный — `{at, new_posts: 0, errors: {}, fatal: "<ClassName>"}` (ключ `fatal` только у проваленного). `store.write_last_pass(conn, at, new_posts, errors, fatal=None)`. Читатели (`health.check`, `status._head`, `status._errors`) понимают оба вида.
- `health.check` с `fatal` → `(False, "last pass failed: <ClassName>")`; `main` печатает `unhealthy: last pass failed: <ClassName>`.
- `status`, первая строка при `fatal`: `last pass 09:00 (FAILED: AuthKeyUnregisteredError; check the session: ops/login.sh)`; без `fatal` — как сейчас.
- **TRANSIENT** (N10) в `app/collector/joins.py`: `(OSError, ServerError, TimedOutError, UnauthorizedError, psycopg.OperationalError)` — имена проверены в Telethon 1.46.0 (`telethon.errors`); ни один класс из `TEXTS` им не подкласс. Для них в `process`: `set_channel_error(conn, id, type(e).__name__, None)` (статус не меняется), `errors[name]` = имя класса, канал остаётся в очереди.
- **Ссылки-инвайты в журнале** (N14): в `calllog.py` `INVITE_RE = r"(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:\+|joinchat/)([\w-]+)"`; `strip_texts` рекурсивно (dict/list) во всех строках заменяет хэш на `<hidden>` (`t.me/+<hidden>`). Логика `target`/`targets` (`HIDDEN` = `hidden` для не-username) остаётся.
- **`TAIL_MAX = 1000`** (N17) в `memory_read.py`: строка `left N: a, b, …` перечисляет имена, пока строка ≤ `TAIL_MAX`, затем `, … and K more`; итог: `left N: a, b, … and K more. Call memory_read again for them`. Если все имена влезают — формат прежний.
- Реестр: строки N8–N18 (Суть начинается с «новое:»), важность: N9 критично; N8, N10, N11, N14 высокая; N12, N13, N15, N18 средняя; N16, N17 низкая. Закрытие — в конце «Проверка» «; исправлено в P4 (пункт N.M)»; N6 закрывается через 1.2, A8 — через 1.4.
- Known issues папок: строки N8–N17 добавляются в 1.1 и удаляются подзадачей, которая их исправляет (вместе со строкой A8 в 1.4).

## Допущения
- FloodStop на пробе обрабатывает существующий `except FloodStop` в `run_pass` («как сейчас»): остаток прохода пропущен, `last_pass` пишется без `fatal`, пинг уходит; следующий проход пропускается по `flood_until`.
- Проба внутри существующего `try` в `run_pass`; при `fatal` joins, сбор и recheck не идут, пинга нет.
- N16: выход из канала с ошибкой CLOSED считается выходом: `LEFT` (`member=false`, `error=NULL`), в `last_pass.errors` не попадает, лог info.
- N10: временная ошибка затирает текст `REQUESTED` у канала с поданной заявкой; в следующем проходе возможен повторный `ImportChatInvite` → снова `REQUESTED`. Приемлемо.
- N11: ошибка канала в `check_channels` идёт только в `last_pass.errors` (строка `channels` не меняется).
- `channels list` после N8 показывает `unread 0` у каналов не `active`/`error` (запрос явно включил `LIST`); контракт `app/mcp/CLAUDE.md` «Unread rule» переписывается.
- Если тест N15 покажет, что SDK прячет текст psycopg-ошибки (как `ValueError` в `test_exception_text_hidden`), код не меняется.

## Сомнения (для автора)
- С `fatal` коллектор unhealthy → `ops/deploy.sh` (`up --wait`) провалится при мёртвой сессии, пока не выполнен `ops/login.sh`. Это записывается в `docs/CHECKLIST.md` (1.6) и `deploy.md`; поведение `deploy.sh` не меняется.

## Чего не делать
Формат курсора и его подпись; `Caddyfile`, `docker-compose.yml`; удаление `echo` (P1 1.12); A2, A4–A6, A12–A15, A17, A21–A23; пункт 6 плана P1. Новых зависимостей и миграций нет. Новых write-вызовов Telegram нет (проба — чтение).

## Пункт 1. Критичное к запуску
Результат: непрочитанное не видно во время загрузки канала; мёртвая сессия даёт красный healthcheck и `FAILED` в `status`; `login.sh` сам останавливает коллектор; временные сбои не выкидывают канал из очереди; курсор не ставит отметку каналу без постов. | Проверка пункта: полный набор тестов и lint зелёные (корневой `CLAUDE.md` «Commands»), `bash -n ops/login.sh`, `docker compose up -d --build`.

- [x] 1.1 Реестр N8–N18 и Known issues (только docs)
  Файлы: `docs/audit/2026-11-26.md`, `app/collector/CLAUDE.md`, `app/mcp/CLAUDE.md` | Что сделать: шапка реестра — вторая строка-источник «Внешний аудит 26.11.2026 по коду P3 (`cad367a`): N8–N18»; правило «Статус» — «исправлено в P3/P4 (пункт N.M)». Строки N8–N18 по колонкам таблицы (Суть «новое: …», Где в коде, Последствие, Важность из «Общих решений», Проверка «подтверждено по коду», Направление = решение из этого плана). N15 — «Проверка»: «проверяется тестом в P4 2.4». N18 — CHECKLIST не говорит: пароль Postgres только при создании тома; `restart collector` после входа; подтверждение пишущих инструментов в claude.ai (A19); подъём только через `deploy.sh` (A20). ID в «Группировку». Known issues: коллектор — N9 (= A8), N10, N11, N16; mcp — N8, N12, N13, N14, N15, N17 (по строке, ≤ 60 символов).
  Образец: строки N6, N7 реестра | Рецепт: нет
  Читать: `docs/audit/2026-11-26.md`, этот план «Общие решения»
  Готово, когда: 11 строк, ID без пропусков, `git diff` только docs | Документация: перечисленные файлы

- [x] 1.2 N8: READABLE — непрочитанное только у `active`/`error`
  Файлы: `app/mcp/tools/status.py`, `fetch_new.py`, `channels.py`, `mark_read.py`, `tests/test_status.py`, `test_fetch_new.py`, `test_mark_read.py`, `test_channels_tool.py` | Что сделать: сначала падающие тесты: канал `joining` (и `new`) с постами без `read_state` — `status` и `fetch_new` его не показывают, `channels list` — `unread 0`; после `active` + `READ_ALL` (`app/collector/joins.py`) — 0 непрочитанного; `mark_read(before_date)` не двигает и не считает каналы `paused`/`joining` (N6). Затем `READABLE` (без `DUP_HIDDEN` — это 2.2) в `UNREAD`, `FRESH`, `LIST`, ветку `before` `ADVANCE`. Docstring `status.py`, `fetch_new.py`, `mark_read.py`.
  Образец: `tests/test_status.py` `test_paused_and_archived_not_counted`, `tests/test_fetch_new.py` `test_paused_and_archived_left_out`, `tests/test_mark_read.py` `test_before_date_and_group` | Рецепт: 5 (пункт «`UNREAD` и `FRESH`»; текст рецепта назвать `READABLE`)
  Читать: файлы выше; концепция «Состояния канала», «`fetch_new`», «`mark_read`»; `docs/architecture/mcp-tools.md`
  Готово, когда: тесты файлов зелёные; снапшоты не изменились или изменены вместе с концепцией | Документация: `app/mcp/CLAUDE.md` «Contracts» (Unread rule) и Known issues (−N8), `mcp-tools.md` (видимость по статусу), концепция (строки 71–72 — `new`/`joining` не видны до `active`; 333; 358), `docs/RECIPES.md` п. 5, реестр N8 и N6 «исправлено в P4 (пункт 1.2)»

- [x] 1.3 N13: курсор канала без постов ничего не отмечает
  Файлы: `app/mcp/tools/mark_read.py`, `tests/test_mark_read.py` | Что сделать: падающий тест: курсор `{<id канала без постов>: 999999}` (`app/common/cursor.py` encode) → `0 channels advanced`, строки `read_state` нет. Затем в `ADVANCE` `COALESCE((SELECT max(p.msg_id) …), 0)`; комментарий у `ADVANCE`.
  Образец: `tests/test_mark_read.py` `test_cursor_mark_above_newest_post_is_lowered` | Рецепт: нет
  Читать: `app/mcp/tools/mark_read.py`, `tests/test_mark_read.py`
  Готово, когда: `test_mark_read.py` зелёный | Документация: `app/mcp/CLAUDE.md` Known issues (−N13), реестр N13

- [x] 1.4 N9 (+A8): проба авторизации и `fatal` в `last_pass`
  Файлы: `app/collector/tg.py`, `poll.py`, `store.py`, `health.py`, `tests/fakes.py`, `tests/test_poll.py`, `test_store.py`, `test_collector_health.py`, `test_tg.py` | Что сделать: падающие тесты: `handlers["GetUsersRequest"]` бросает `AuthKeyUnregisteredError` → нет вызовов joins и `GetHistoryRequest`, `last_pass` = `{…, fatal: "AuthKeyUnregisteredError"}`, пинга нет; `health.check` → unhealthy; FloodWait на пробе → как `test_long_flood_stops_pass`. Затем по «Общим решениям»: `READS`, ответ по умолчанию в `FakeClient`, проба в `run_pass`, `write_last_pass(fatal=)`, `health.check`. Тесты с `client.floods`/`client.calls` теперь видят пробу первой — поправить ожидания, не поведение. Docstring `poll.py`, `health.py`.
  Образец: `run_pass` + `tests/test_poll.py` `test_long_flood_stops_pass`; `tests/test_collector_health.py` `test_fresh_pass_is_healthy_stale_is_not` | Рецепт: 6 (все пункты), 2 (смысл ключа `last_pass`)
  Читать: файлы выше; `tests/CLAUDE.md` «Fake samples»; `docs/architecture/collector.md` «Pass», «Request wrapper»; концепция «Цикл опроса»
  Готово, когда: тесты коллектора (`app/collector/CLAUDE.md` «How to change») зелёные, `test_guard_collector_requests` зелёный | Документация: `app/collector/CLAUDE.md` (Contracts «Pass», Known issues −A8/−N9), `collector.md`, `database.md` (`last_pass`, `write_last_pass`), `deploy.md` (healthcheck: `fatal` → unhealthy, вместо фразы про A8), концепция «Цикл опроса» (шаг пробы, `fatal` в п. 5), реестр N9 и A8

- [x] 1.5 N9: строка `FAILED` в `status`
  Файлы: `app/mcp/tools/status.py`, `tests/test_status.py` | Что сделать: падающий тест: `last_pass` с `fatal` → первая строка содержит `last pass 09:00 (FAILED: AuthKeyUnregisteredError; check the session: ops/login.sh)`; `last_pass` без `fatal` — как раньше (`test_stale_pass_and_past_flood`). Правка `_head`.
  Образец: `tests/test_status.py` `test_stale_pass_and_past_flood` | Рецепт: 4
  Читать: `app/mcp/tools/status.py` (`_head`), концепция «`status`», `docs/architecture/mcp-tools.md` («`status`»)
  Готово, когда: `test_status.py` зелёный; снапшоты `status_*` не изменились или обновлены вместе с концепцией | Документация: концепция «`status`» (вариант `FAILED`), `mcp-tools.md`, `app/mcp/guide.md` если там описана строка `last pass`

- [x] 1.6 N9: `ops/login.sh` останавливает и запускает коллектор
  Файлы: `ops/login.sh`, `docs/CHECKLIST.md` | Что сделать: `docker compose stop collector` → вход (`docker compose run --rm collector python -m app.collector.login`, код выхода сохранить без `set -e`-обрыва) → `docker compose start collector` всегда (ошибка `start` — предупреждение, код не меняет) → `exit` с кодом входа. Шапка скрипта. CHECKLIST шаг «Вход в Telegram» (б): `docker compose restart collector` не нужен, коллектор запускает `login.sh`; мёртвая сессия → `status` `FAILED …`, collector unhealthy, `deploy.sh` (`--wait`) падает до `ops/login.sh`.
  Образец: `ops/restore.sh` (остановка и запуск сервисов) | Рецепт: нет
  Читать: `ops/login.sh`, `ops/restore.sh`, `ops/CLAUDE.md`, `docs/CHECKLIST.md` шаг «Вход в Telegram»
  Готово, когда: `bash -n ops/login.sh` (корневой `CLAUDE.md` «Commands») | Документация: `ops/CLAUDE.md` (строка `login.sh`), `collector.md` «Login», `deploy.md` (`ops/login.sh`)

- [x] 1.7 N10: временные ошибки не выкидывают канал из очереди
  Файлы: `app/collector/joins.py`, `tests/test_joins.py` | Что сделать: падающие тесты: `ConnectionError` на `CheckChatInviteRequest` и на `JoinChannelRequest` → статус `new`/`joining` остаётся, `error` = `ConnectionError`, в `errors` имя класса, следующий проход повторяет; `InviteHashExpiredError` → `error` + `EXPIRED`, как раньше. Затем `TRANSIENT` по «Общим решениям», ветка перед общим `except Exception`.
  Образец: `tests/test_joins.py` `test_errors_are_fixed_texts_without_invite_hash`, `test_join_flood_keeps_queue_and_loads_members` | Рецепт: 5 (переход статуса не меняется — только проверить `app/collector/CLAUDE.md` «Contracts»)
  Читать: `app/collector/joins.py` (`process`, `error_text`), `tests/test_joins.py` (класс `Telegram`), `tests/fakes.py`
  Готово, когда: `test_joins.py`, `test_poll.py` зелёные | Документация: `app/collector/CLAUDE.md` (Contracts статусов: временные ошибки, Known issues −N10), `collector.md` (joins), реестр N10

## Пункт 2. Надёжность и утечки
Результат: конфликт username не роняет коллектор; репост не прячется за нечитаемым оригиналом; инвайт-ссылки не попадают в журнал; поведение ошибок инструментов проверено тестом. | Проверка пункта: полный набор и lint зелёные.

- [x] 2.1 N11: recheck — savepoint на канал и обёртка в `run_pass`
  Файлы: `app/collector/recheck.py`, `poll.py`, `tests/test_recheck.py`, `test_poll.py` | Что сделать: падающий тест: два канала, у одного новый username занят третьей строкой (`channels_username_uq`) → проход завершён, `last_pass` записан, `errors[<канал>]` = `UniqueViolation`, второй канал обновлён. Затем в `check_channels` каждый канал пачки в `async with conn.transaction()`, ошибка БД → `errors[name]` = имя класса; в `run_pass` блок recheck (`if start is not None:`) в `try`: `except FloodStop: raise`, `except Exception` → `errors["recheck"]` = имя класса, лог, `recheck.done` не вызывается.
  Образец: `tests/test_recheck.py` `test_channels_check_failed_batch`, `test_failing_channel_does_not_stop_recheck` | Рецепт: нет
  Читать: `app/collector/recheck.py`, `poll.py` (`run_pass`), `app/collector/store.py` `update_username`, `tests/test_recheck.py`
  Готово, когда: тесты коллектора зелёные | Документация: `app/collector/CLAUDE.md` (Traps «one transaction per batch», Known issues −N11), `collector.md` «Recheck», реестр N11

- [x] 2.2 N12: `DUP_HIDDEN` только при читаемом канале оригинала
  Файлы: `app/mcp/tools/status.py`, `tests/test_fetch_new.py`, `test_status.py` | Что сделать: падающий тест: оригинал непрочитан в канале `archived` (и `paused`) → дубль показан в `fetch_new` (с `repost of …`) и посчитан в `status`; оригинал в `active` → скрыт, как раньше. Затем `DUP_HIDDEN` по «Общим решениям». Комментарий у `DUP_HIDDEN`.
  Образец: `tests/test_fetch_new.py` `test_duplicate_hidden_until_original_read`, `tests/test_status.py` `test_duplicate_of_a_read_post_counts` | Рецепт: нет
  Читать: `app/mcp/tools/status.py`, `fetch_new.py` (`FRESH`, `_links`), `channels.py` `LIST`, `mark_read.py` `ADVANCE` (используют `DUP_HIDDEN`)
  Готово, когда: `test_status.py`, `test_fetch_new.py`, `test_mark_read.py`, `test_channels_tool.py` зелёные | Документация: `app/mcp/CLAUDE.md` (Traps: алиас `c` в `DUP_HIDDEN`, Known issues −N12), `mcp-tools.md`, концепция «`fetch_new`» если описывает скрытие дублей, реестр N12

- [x] 2.3 N14: инвайт-ссылки скрыты во всех аргументах журнала
  Файлы: `app/mcp/calllog.py`, `tests/test_mcp_transport.py` | Что сделать: падающие тесты: `strip_texts` на вложенных dict/list со ссылками `https://t.me/+H`, `t.me/joinchat/H`, `telegram.me/+H`; через `Client(mcp)` (`mcp_db`) вызовы `channel_posts(channel=…)`, `fetch_new(channels=[…])`, `search(…, channels=[…])`, `memory_read(channels=[…])` с инвайтом → в `tool_calls.args` нет хэша. Затем `INVITE_RE` и рекурсивная замена по «Общим решениям».
  Образец: `tests/test_mcp_transport.py` `test_strip_texts`, `test_every_tool_logged` | Рецепт: 1 (последний пункт: секрет не в журнале)
  Читать: `app/mcp/calllog.py`, `tests/test_mcp_transport.py`, `app/common/targets.py` (`parse`, формы инвайта)
  Готово, когда: `test_mcp_transport.py`, `test_channels_tool.py` зелёные | Документация: `app/mcp/CLAUDE.md` (Files `calllog.py`, Invariants, Known issues −N14), `mcp-tools.md` (журнал), реестр N14

- [x] 2.4 N15: что видит клиент при psycopg-ошибке инструмента
  Файлы: `tests/test_mcp_transport.py`, при необходимости `app/mcp/calllog.py` | Что сделать: тест через `Client` (как `test_exception_text_hidden`): инструмент вызывает реальное нарушение `CHECK` в БД (psycopg `CheckViolation`); проверить `is_error`, отсутствие текста исключения и имени ограничения в ответе, строку `tool_calls` с `ok=false`. Текст виден → в `logged` после записи `ok=false`: `log.warning("%s failed (%s)", tool, ClassName)`, затем `raise RuntimeError("<tool> failed on the server (<ClassName>). Retry once; if it fails again, tell the user to check the server logs") from None`; тест проверяет этот текст. Не виден → кода нет. В обоих случаях поправить docstring `logged` (сослаться на тест).
  Образец: `tests/test_mcp_transport.py` `test_exception_text_hidden` | Рецепт: нет
  Читать: `app/mcp/calllog.py`, `tests/test_mcp_transport.py` (фикстура `mcp_db`, `calls`)
  Готово, когда: `test_mcp_transport.py` зелёный | Документация: `app/mcp/CLAUDE.md` (Invariants, Known issues −N15), реестр N15: «исправлено в P4 (пункт 2.4)» или «не подтверждено: <итог теста>»

## Пункт 3. Мелочи и документация
Результат: архивный закрытый канал не дёргается каждый проход; `memory_read` всегда в `page_chars`; CHECKLIST и реестр готовы к запуску. | Проверка пункта: полный набор и lint зелёные.

- [ ] 3.1 N16: выход из закрытого канала = выход
  Файлы: `app/collector/joins.py`, `tests/test_joins.py` | Что сделать: падающий тест: `LeaveChannelRequest` бросает `ChannelPrivateError` → `member=false`, `error` NULL, нет записи в `errors`; следующий проход не шлёт `LeaveChannelRequest`; другая ошибка — как `test_failed_leave_keeps_member_and_others_leave`. Затем в `leave_archived`: `error_text(e) == CLOSED` → `LEFT`.
  Образец: `tests/test_joins.py` `test_failed_leave_keeps_member_and_others_leave` | Рецепт: нет
  Читать: `app/collector/joins.py` (`leave_archived`), `tests/test_joins.py`
  Готово, когда: `test_joins.py` зелёный | Документация: `app/collector/CLAUDE.md` (Contracts «Membership», Known issues −N16), `collector.md` (leave), реестр N16

- [ ] 3.2 N17: строка `left` в `memory_read` ограничена `TAIL_MAX`
  Файлы: `app/mcp/tools/memory_read.py`, `tests/test_memory_read.py` | Что сделать: падающий тест: 30 каналов × 40 тем (объём блоков больше `page_chars`) → ответ ≤ `page_chars`, последняя строка `left N: … and K more. Call memory_read again for them`, нет обрезанных имён. Затем `TAIL_MAX` и сборка строки по «Общим решениям» (и для резерва `Page`, и для итоговой строки). Если `topics` ограничен числом, подобрать данные под предел `page_chars` через `state`.
  Образец: `tests/test_memory_read.py` `test_budget_names_what_is_left`, `test_topic_blocks_named_in_left` | Рецепт: 4
  Читать: `app/mcp/tools/memory_read.py` (`render`), `app/mcp/formatters.py` (`Page`), концепция «`memory_read`»
  Готово, когда: `test_memory_read.py`, `test_cli_memory.py` зелёные; снапшоты не изменились | Документация: концепция «`memory_read`» и `mcp-tools.md` (вариант `… and K more`), `app/mcp/CLAUDE.md` (Files, Known issues −N17), реестр N17

- [ ] 3.3 N18: CHECKLIST, сверка документов
  Файлы: `docs/CHECKLIST.md`, `docs/audit/2026-11-26.md`, корневой `CLAUDE.md`, `docs/architecture/*` | Что сделать: CHECKLIST (по-русски): (а) `POSTGRES_PASSWORD` не менять после первого деплоя — Postgres читает его только при создании тома (смена — `deploy.md`, `\password`); (в) в claude.ai для коннектора включить подтверждение для `channels`, `mark_read`, `remember`, `memory_rewrite` (A19); (г) поднимать сервисы только через `ops/deploy.sh` (A20); (б) уже в 1.6 — сверить. Реестр N18 «исправлено в P4 (пункт 3.3)»; проверить, что у всех исправленных N8–N17 есть приписка и Known issues папок без закрытых. Корневой `CLAUDE.md` «Project state»: P3 в `main`, P4 на ветке `task/P4-prod-fixes`. `docs/architecture/collector.md`/`mcp-tools.md`: проба и `fatal`, видимость по статусу — сверить.
  Образец: нет | Рецепт: нет
  Читать: `docs/CHECKLIST.md`, реестр, `docs/architecture/deploy.md` (`POSTGRES_PASSWORD`), этот план
  Готово, когда: `git diff` только docs; `grep -n "restart collector" docs/` пуст | Документация: перечисленные файлы

## Готово, когда (весь план)
Полный набор тестов и lint зелёные (корневой `CLAUDE.md` «Commands»); миграций нет (чистая БД — через шаблон тестов); `bash -n ops/login.sh`; снапшоты и разделы концепции синхронны; реестр: N8–N18 со статусом, A8 и N6 «исправлено в P4»; `git diff main` сверен с Hard rules (3: только чтение `GetUsersRequest` добавлено, write-вызовов 4) и инвариантами. Слияние в `main` — автор.

## Отчёт
(после пункта и в конце: подзадачи → коммиты, проверено, упрощено, сомнения)
