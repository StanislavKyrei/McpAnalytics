# P5 — исправления по внешнему ревью 27.11.2026 (review-fixes)
Ветка: task/P5-review-fixes

## Цель
Закрыть до первого деплоя находки внешнего ревью кода P4 (`0ea1a3a`): коллектор переживает обрыв сети и ошибки каналов, схема сама держит целостность, тяжёлые запросы идут по индексам, выдача MCP листается без потерь и подделок, память листается и не дублирует, логи без чужого текста, ops и CHECKLIST готовы к восстановлению. Решения заданы запросом; противоречие с кодом, концепцией или CLAUDE.md → вопрос автору.

## Контекст
- Корневой `CLAUDE.md` (Hard rules 3, 5, 6, 8, 10; инварианты; Simplicity), `docs/RECIPES.md` (1, 2, 3, 4, 6, 7, 8), папочные `CLAUDE.md`.
- `docs/spec/concept-v2.md`: «Новый канал», «Цикл опроса», «Записи в Telegram», «База данных», «Общие правила», «`status`», «`fetch_new`», «`mark_read`», «`get_posts`, `channel_posts`, `search`», «`memory_read`», «`remember`», «`memory_rewrite`», «`channels`», «Доступ к MCP».
- Реестр `docs/audit/2026-11-26.md` (A1–A28, N1–N19). Темы `docs/architecture/*.md`.
- Проверка находок ревью по коду: все подтверждены, кроме частичных — см. «Проверка находок».

## Проверка находок (итог; подробности — в строках реестра 1.1–1.2)
- Подтверждено по коду: все находки пунктов 2–7 и A4, A5, A6, A12–A15, A20, N3, N19.
- Частично: (а) дубль канала (N23) не повторяется «каждый проход» — `error` «прочее» до ручного `resume`, после которого падает снова; (б) `ChannelInvalidError` в `_known` (N22) не пойман, но общий `except` даёт тот же `CLOSED`, инвайт при этом не пробуется; (в) `channels.LIST` (N27) — коррелированный подзапрос по `channel_id`, индекс `(channel_id, msg_id)` применим, полного прохода нет; переписывается только `UNREAD`, `LIST` — только если EXPLAIN в 3.7 покажет Seq Scan; (г) `start_interval` (N43): на Docker ≥ 25 умолчание уже 5 s, на < 25 ключ не поддерживается — явный ключ только фиксирует намерение, плюс требование Docker ≥ 25 в CHECKLIST; (д) поведение Telethon после исчерпания `connection_retries` (N20) — по коду и знанию Telethon 1.x, вживую не проверено.

## Общие решения
- **Реестр:** N20 переподключение Telethon (высокая) · N21 `UserNotParticipantError` при выходе (средняя) · N22 `_known`/username (средняя) · N23 дубль канала (средняя) · N24 `REQUESTED` и частота `CheckChatInvite` (низкая) · N25 трассировка коллектора (низкая) · N26 целостность в БД: ref канала, `read_state`, `dup_of`, `forecasts` (низкая) · N27 `UNREAD` и `before_date` без индекса (средняя) · N28 квота страницы (высокая) · N29 курсор без фильтра и вида (высокая) · N30 подделка структуры текстом поста (средняя) · N31 резонанс по ранним просмотрам (средняя) · N32 хвост альбома (низкая) · N33 строки `status` idle/joins (низкая) · N34 `page_chars` и отрицательный `room` (низкая) · N35 обрезка вместо страниц в `status`/`channels`/`remember` (низкая) · N36 `memory_read` не листается (высокая) · N37 неизвестная тема (средняя) · N38 повтор карточки (низкая) · N39 ошибка БД в `remember` откатывает пакет (низкая) · N40 `+HASH`, `tg://join` в журнале (низкая) · N41 пул без проверки соединений (средняя) · N42 `image prune` (низкая) · N43 `start_interval` (низкая) · N44 сообщение `restore.sh` (низкая) · N45 CHECKLIST: восстановление, `.env`, мониторинг (средняя) · N46 guide: «одна часть — один чат» (низкая). Закрытие — «; исправлено в P5 (пункт N.M)».
- **`trace(e)`** в `app/common/errors.py`: `type(e).__name__ + "\n" + "".join(traceback.format_tb(e.__traceback__))` — без текста исключения и цепочки причин. Пользователи: `app/collector/__main__.py` (2.7), `app/mcp/calllog.py` (6.1).
- **`last_pass` сетевой сбой:** `{…, fatal: "<Class>", net: true}`, если ошибка — `OSError` или `TimeoutError` (в т.ч. `ConnectionError`) на `connect()` или пробе; `write_last_pass(..., fatal=, net=False)`. `status`: `last pass 09:00 (FAILED: Telegram unreachable: ConnectionError)`; без `net` — как сейчас. `health.check` — unhealthy при любом `fatal` (как сейчас).
- **Дубль канала:** текст `DUPLICATE = "дубль канала #{id}"` (id строки, уже владеющей `tg_id`), статус `error`; в списке «Записи в Telegram» концепции.
- **Заявка:** `error = REQUESTED` не затирается временной ошибкой; канал с `REQUESTED` проверяется `CheckChatInviteRequest` не чаще раза в `state.recheck_hours`, время последней проверки — `channels.last_polled_at` (у не-`active` канала не используется; смысл описать в `database.md`).
- **Курсор** (`app/common/cursor.py`): к `{<id>: msg_id, "p": N}` добавляются `"k"`: `"new"` (fetch_new) | `"chan"` (channel_posts) и фильтр fetch_new: `"g": "<группа>"` или `"c": [id, …]` (по возрастанию). Без `"k"` — курсор до P5: принимается как раньше. `fetch_new` без `group`/`channels` берёт фильтр из курсора; явный другой фильтр → `bad_cursor`. `mark_read` с `"k": "chan"` → `bad_cursor` («pass the cursor of fetch_new»); `channel_posts` с `"k": "new"` → `bad_cursor`.
- **Квота по кругам** (`fetch_new`): круг 1 — до `page_per_channel` единиц каждого канала в порядке каналов; пока на странице есть место — следующие круги по `page_per_channel` тех же каналов; на странице посты канала идут подряд по `msg_id` под одной строкой канала; остановка на первой не влезшей единице. Курсор: последний выданный `msg_id` канала (или `top`, если выданы все), `left` точный.
- **A12:** `DUP_HIDDEN` скрывает дубль, только если канал оригинала среди выбранных (`%(only)s::bigint[] IS NULL OR o.channel_id = ANY(%(only)s)`); иначе дубль выдаётся с `repost of <ref>`. `status` — без фильтра (как сейчас); `mark_read` по курсору считает с фильтром курсора.
- **Текст поста:** каждая строка текста (fetch_new, channel_posts, get_posts, search-сниппет) печатается с префиксом `> ` (пустая строка — `>`); заголовки, `also:`, строки канала — без префикса. Бюджет страницы и константы оценки `status` учитывают префикс.
- **Резонанс:** `xN.N` (без `~x`) только если `views_updated_at − date ≥ FRESH_AGE` (1 день); иначе `views 950 @3h` — возраст поста на момент замера, целые часы. Медиана — как сейчас.
- **Хвост альбома:** часть альбома выше отметки при первой части не выше её → пост с ref и датой первой части альбома, пометка `album continued · N <виды>` (N — новые части), текст: подпись альбома (тексты прочитанных частей), затем тексты новых.
- **`status`:** без `last_pass` строка ошибок `errors: none · collector: no pass yet`. `joins: 3 queued · 2 to identify · 4/15 in 24 h · join flood: none`: `to identify` — `new`/`joining`, `tg_id IS NULL`, не `member`, не `REQUESTED`; `queued` — `QUEUED` с `tg_id IS NOT NULL`. `channels list`: `to identify` вместо `in queue N`; место в очереди — только среди опознанных.
- **Новый код ошибки `server_error`** (`CODES`, концепция «Общие правила»): сбой БД записи `remember` (`N. ERROR server_error: item failed on the server (<Class>). Retry it once`) и `page_chars` ниже предела.
- **`PAGE_MIN = 2000`** — константа в `app/common/state.py` рядом с `DEFAULTS` (проверка значения, не настройка); `page_chars < PAGE_MIN` → `ERROR server_error: state.page_chars <N> is below 2000. Tell the user to fix it on the server`.
- **`memory_read`:** аргумент `skip: int = 0` (< 0 → `bad_args`) — число уже выданных блоков, порядок блоков детерминирован; строка `left N blocks, next: <имя>. Call memory_read with the same arguments and skip=<M>`; `TAIL_MAX` удаляется. Неизвестная тема: `## <тема> · <канал> · no such topic; similar: a, b` (без похожих — `no such topic`), поиск — SQL `SIMILAR` из `remember.py`, перенесённый в `app/mcp/memory_common.py`.
- **Карточка:** `text` и `head` равны текущим, `version` = текущая или текущая − 1 → `OK: card already saved · <канал> · vN`, ничего не пишет.
- **`tool_calls.ok`:** false, если любая строка ответа начинается с `ERROR` или `<n>. ERROR` (`(?m)^(\d+\. )?ERROR`).
- **Миграция `005_review_fixes.sql`:** `posts` `UNIQUE (channel_id, id)`, `CHECK (dup_of <> id)`, `posts_dup_idx (dup_of) WHERE dup_of IS NOT NULL`, столбец `norm text GENERATED ALWAYS AS (<выражение dedup._norm>) STORED` + `posts_norm_trgm_idx` GIN `gin_trgm_ops`; `dossier`, `forecasts` `FOREIGN KEY (channel_id, post_id) REFERENCES posts (channel_id, id)`; `forecasts` `CHECK ((status = 'open') = (closed_at IS NULL))`; `read_state` триггер `BEFORE UPDATE`: `NEW.read_until_id = GREATEST(OLD, NEW)`; `channels_invite_uq ON channels (invite) WHERE invite IS NOT NULL`; снять `cards_text_check`, `cards_head_check`; `dossier_note_uq ON dossier (topic_id, text) WHERE kind = 'note'`.
- **A20:** `caddy` в `docker-compose.yml` стартует через `entrypoint: sh -c` с проверкой длины `MCP_PATH_SECRET` и `MCP_TOKEN` (≥ 32, как `SECRET_MIN` в `deploy.sh`), затем `exec caddy run …`; `$$` в compose — проверка идёт в контейнере, а не при интерполяции, поэтому локальный `docker compose up` без `.env` и CI не меняются (caddy — профиль `prod`).

## Допущения
- `pydantic` установлен как зависимость `mcp` (`uv.lock`); импорт `pydantic.Field` для описания `items` в `remember` (A13) — не новая зависимость, `pyproject.toml` не меняется. Валидацию SDK не включаем (только `description`), чтобы ошибка одной записи не отменяла пакет.
- `before_date` в `mark_read`: последний пост канала старше даты = по `ORDER BY date DESC, msg_id DESC LIMIT 1` через `posts_ch_date_idx` (msg_id канала растёт с датой).
- `DUP_HIDDEN` с фильтром: дубль, оригинал которого в другой части плана, выходит в своей части с `repost of`; оценка объёма `status` по частям может разойтись на эти посты (в пределах 10 % теста).
- Пустая БД до деплоя: миграция 005 не встретит дублей `invite`, нарушений `dup_of`/`closed_at`.
- `read_state` не уменьшается ни одним писателем (`joins.READ_ALL`, `mark_read`); триггер это закрепляет.

## Чего не делать
HMAC курсора; страницы для `status`/`channels`/`remember` (вопрос автору); упрощения и продуктовые идеи из «Вопросов»; A21, rate-limit; удаление `echo`; новые write-вызовы Telegram; новые зависимости; смена формата ref.

## Пункт 1. Реестр и основа
Результат: реестр содержит N20–N46, `CLAUDE.md` «Project state» актуален. | Проверка пункта: `git diff` только docs, ID без пропусков.

- [x] 1.1 Реестр: строки N20–N27 (коллектор, БД)
  Файлы: `docs/audit/2026-11-26.md` | Что сделать: шапка — источник «Внешнее ревью 27.11.2026 по коду P4 (`0ea1a3a`): N20–N46; основа P5 (`docs/tasks/P5-review-fixes.md`)»; правило «Статус» — «P3/P4/P5». Строки N20–N27 по колонкам (Суть «новое: …», Где в коде, Последствие, Важность из «Общих решений», Проверка из «Проверка находок», Направление = решение плана). ID в «Группировку».
  Образец: строки N9–N11 реестра | Рецепт: нет
  Читать: реестр; этот план («Проверка находок», «Общие решения», пункты 2–3); `app/collector/poll.py` `serve`, `main`; `joins.py` `_known`, `enter`, `leave_archived`, `process`
  Готово, когда: 8 строк, формат таблицы цел | Документация: реестр
- [x] 1.2 Реестр: строки N28–N46 (выдача, память, логи, ops)
  Файлы: `docs/audit/2026-11-26.md` | Что сделать: как 1.1 для N28–N46. N35 — Направление «вопрос автору». В «Проверка» уже открытых A4, A5, A6, A12–A15, A20, N3, N19 ничего не менять (закрывают подзадачи).
  Образец: строки N12–N17 | Рецепт: нет
  Читать: реестр; этот план (пункты 4–7); `app/mcp/tools/fetch_new.py` `render`, `app/common/cursor.py`, `app/mcp/tools/memory_read.py` `render`
  Готово, когда: 19 строк, ID N20–N46 подряд | Документация: реестр
- [x] 1.3 «Project state» и Known issues
  Файлы: корневой `CLAUDE.md`, `app/collector/CLAUDE.md`, `app/mcp/CLAUDE.md`, `app/common/CLAUDE.md`, `ops/CLAUDE.md`, `db/migrations/CLAUDE.md` | Что сделать: «Project state»: P4 слит в `main` (`0ea1a3a`), P5 на ветке `task/P5-review-fixes`, план. Known issues: по строке ≤ 60 символов на ID: коллектор N20–N25; mcp N28–N39, N40; common N29 (cursor), N41; ops N42–N44; migrations N26.
  Образец: Known issues в `app/mcp/CLAUDE.md` | Рецепт: нет
  Читать: перечисленные файлы | Готово, когда: `git diff` только docs | Документация: перечисленные

## Пункт 2. Коллектор
Результат: коллектор переподключается к Telegram, не дёргает каналы зря, не падает молча и не печатает чужой текст. | Проверка пункта: тесты коллектора (`app/collector/CLAUDE.md` «How to change»), полный набор и lint (корневой `CLAUDE.md` «Commands»).

- [x] 2.1 N20: переподключение перед проходом
  Файлы: `app/collector/poll.py`, `store.py`, `tests/fakes.py`, `tests/test_poll.py`, `tests/test_store.py` | Что сделать: `FakeClient`: `is_connected()`, `connect()`, `disconnect_after: int | None` (после N вызовов — «отключён», вызов бросает `ConnectionError`), `connect_fails`. Падающие тесты: отключённый клиент → `serve` зовёт `connect()` перед проходом, проход идёт; `connect()` бросает `OSError` → `last_pass` `{fatal: "OSError", net: true}`, нет joins, сбора, пинга; проба бросает `ConnectionError` → `net: true`; `AuthKeyUnregisteredError` — без `net`. Затем `serve` (connect перед `run_pass`), `run_pass` (`net`), `write_last_pass(net=)`.
  Образец: `tests/test_poll.py` `test_dead_session_fails_pass`, `test_notify_wakes_the_loop` | Рецепт: 2 (смысл `last_pass`), 6 (фейк)
  Читать: файлы выше; `tests/CLAUDE.md` «Fake samples»; `docs/architecture/collector.md` «Poll loop»; концепция «Цикл опроса»
  Готово, когда: `test_poll.py`, `test_store.py`, `test_collector_health.py` зелёные | Документация: `app/collector/CLAUDE.md` (Contracts «Pass», −N20), `collector.md`, `database.md` (`last_pass.net`), концепция «Цикл опроса» п. 1, 5
- [x] 2.2 N20: `status` — «Telegram unreachable»
  Файлы: `app/mcp/tools/status.py`, `tests/test_status.py` | Что сделать: падающий тест: `last_pass` с `net: true` → `last pass 09:00 (FAILED: Telegram unreachable: ConnectionError)`, без `ops/login.sh`; без `net` — `test_failed_pass` как раньше. Правка `_head`.
  Образец: `tests/test_status.py` `test_failed_pass` | Рецепт: 4
  Читать: `status.py` `_head`; концепция «`status`»; `docs/architecture/mcp-tools.md` «`status`»
  Готово, когда: `test_status.py` зелёный | Документация: концепция «`status`» (строка FAILED), `mcp-tools.md`, `app/mcp/guide.md` «Errors», реестр N20
- [x] 2.3 N21: `UserNotParticipantError` при выходе = выход
  Файлы: `app/collector/joins.py`, `tests/test_joins.py` | Что сделать: падающий тест: `LeaveChannelRequest` бросает `UserNotParticipantError` → `member=false`, `error` NULL, нет в `errors`, следующий проход не шлёт `LeaveChannelRequest`. Затем в `leave_archived` эта ошибка — как `CLOSED` (`LEFT`).
  Образец: `tests/test_joins.py` `test_leave_of_closed_channel_counts_as_left` | Рецепт: нет
  Читать: `joins.py` `leave_archived`, `TEXTS`, `error_text`; `tests/test_joins.py` (класс `Telegram`)
  Готово, когда: `test_joins.py` зелёный | Документация: `app/collector/CLAUDE.md` («Membership», −N21), `collector.md`, реестр N21
- [x] 2.4 N22: `ChannelInvalidError` и путь по username
  Файлы: `app/collector/joins.py`, `tests/test_joins.py` | Что сделать: падающие тесты: известный `tg_id`, `GetChannelsRequest` бросает `ChannelInvalidError`, есть username → `ResolveUsernameRequest` (в пределах `resolve_per_pass`; бюджет кончился — ждёт без ошибки), новый `access_hash` сохранён, дальше как обычно; нет username, есть инвайт → путь инвайта; ничего → `CLOSED`. `known=None`, без инвайта, с username → путь по username, а не `NotAChannel`. Затем `_known` ловит `ChannelInvalidError`, `enter` ведёт по порядку tg_id → username → инвайт → `CLOSED`.
  Образец: `tests/test_joins.py` `test_known_channel_checked_before_invite`, `test_resolve_limit_per_pass` | Рецепт: 6
  Читать: `joins.py` (`_known`, `enter`, `_save`, `process`); концепция «Новый канал» п. 2
  Готово, когда: `test_joins.py` зелёный | Документация: концепция «Новый канал» п. 2, `app/collector/CLAUDE.md` (−N22), `collector.md`, реестр N22
- [x] 2.5 N23: дубль канала — `дубль канала #<id>`
  Файлы: `app/collector/joins.py`, `tests/test_joins.py` | Что сделать: падающий тест: две строки (`@name` и инвайт) одного канала → вторая получает `error` = `дубль канала #<id первой>`, статус `error`, в `errors` этот текст, следующий проход её не трогает; первая работает. Затем в `_save` `UniqueViolation` по `tg_id` → `DUPLICATE` (`SELECT id FROM channels WHERE tg_id = …` отдельным запросом после отката).
  Образец: `tests/test_joins.py` `test_errors_are_fixed_texts_without_invite_hash` | Рецепт: нет
  Читать: `joins.py` (`_save`, `TEXTS`, `error_text`, `process`); концепция «Записи в Telegram»
  Готово, когда: `test_joins.py` зелёный | Документация: концепция «Записи в Telegram» (текст), `app/collector/CLAUDE.md`, `collector.md`, реестр N23 (часть; гонка `add_target` — 3.2)
- [x] 2.6 N24: `REQUESTED` не затирается, проверка заявки раз в `recheck_hours`
  Файлы: `app/collector/joins.py`, `app/collector/store.py`, `tests/test_joins.py` | Что сделать: падающие тесты: канал с `REQUESTED` и `ConnectionError` на `CheckChatInviteRequest` → `error` остаётся `REQUESTED`, `ImportChatInviteRequest` в следующем проходе не шлётся; два прохода подряд → `CheckChatInviteRequest` один раз; через `recheck_hours` — снова. Затем: `TRANSIENT` не меняет `REQUESTED`; `PENDING`/`enter` пропускают `REQUESTED` с `last_polled_at` моложе `recheck_hours`; проверка заявки пишет `last_polled_at`.
  Образец: `tests/test_joins.py` `test_invites_already_member_import_and_request`, `test_transient_errors_keep_queue_and_retry` | Рецепт: нет
  Читать: `joins.py` (`PENDING`, `enter`, `process`), `store.py` `set_channel_error`; концепция «Новый канал»
  Готово, когда: `test_joins.py` зелёный | Документация: `app/collector/CLAUDE.md`, `collector.md`, `database.md` (`last_polled_at` у заявки), концепция «Новый канал», реестр N24
- [x] 2.7 N25: падение коллектора — имя класса и кадры, код 1
  Файлы: `app/common/errors.py`, `app/collector/__main__.py`, `tests/test_poll.py` (или новый `tests/test_collector_main.py`) | Что сделать: `trace(e)` по «Общим решениям». Падающий тест: `main` (через подмену `serve`/`poll.main`) бросает psycopg-ошибку с `DETAIL` → лог содержит имя класса и кадры, нет текста ошибки, `SystemExit(1)`. Затем `__main__.py`: `try: asyncio.run(…) except Exception as e: log.error("collector crashed: %s", trace(e)); sys.exit(1)`.
  Образец: `tests/test_poll.py` `test_main_waits_without_session` | Рецепт: нет
  Читать: `app/collector/__main__.py`, `poll.py` `main`, `app/common/errors.py`, `tests/CLAUDE.md`
  Готово, когда: тесты коллектора зелёные | Документация: `app/common/CLAUDE.md` (`trace`), `app/collector/CLAUDE.md` (−N25), `tests/CLAUDE.md` (новый файл), реестр N25

## Пункт 3. Миграция 005, целостность и производительность
Результат: схема держит ref канала, отметки и дубли; тяжёлые запросы идут по индексам, это закреплено тестом планов. | Проверка пункта: полный набор и lint; миграции на чистой БД (`docker compose exec -T mcp python -m app.common.migrate`).

- [x] 3.1 Миграция `005_review_fixes.sql`
  Файлы: `db/migrations/005_review_fixes.sql`, `tests/test_schema.py` | Что сделать: всё из «Общих решений» → «Миграция»; выражение `norm` — точная копия `app/collector/dedup.py` `_norm` (только immutable-функции). Тесты: FK отклоняет ref чужого канала в `dossier`/`forecasts`, `_global` (`channel_id` NULL) проходит; `read_state` не уменьшается; `dup_of = id` отклонён; `forecasts` open с `closed_at` отклонён; два одинаковых `invite` отклонены; длинная карточка проходит БД; два одинаковых note `_global` отклонены; `norm` = `_norm(text)` на образцах (ссылки, эмодзи, хэштеги).
  Образец: `tests/test_schema.py` `test_cards_checks_unique_and_history`, `test_dossier_checks` | Рецепт: 1, 7 (A15, A17), 8 (имена индексов)
  Читать: `db/migrations/001_init.sql`, `003_memory.sql`, `db/migrations/CLAUDE.md`, `app/collector/dedup.py` `_norm`; концепция «База данных»
  Готово, когда: `test_schema.py`, `test_migrate.py`, полный набор зелёные | Документация: `db/migrations/CLAUDE.md`, `database.md`, концепция «База данных» (SQL и лимиты карточки — только `state`), корневой Hard rule 5 и `RECIPES.md` п. 7 (ref канала проверяет и БД), реестр A15, A17, N26 (+ A6 — индекс)
- [x] 3.2 N23: `add_target` без дублей при гонке
  Файлы: `app/common/targets.py`, `tests/test_channels_tool.py` (или `tests/test_import_channels.py`) | Что сделать: падающий тест: `add_target` с инвайтом (и username), строка уже вставлена между `FIND` и `ADD` (второе соединение) → ответ «already known», строк одна. Затем `ADD … ON CONFLICT DO NOTHING RETURNING`, пусто → повторный `FIND`.
  Образец: `tests/test_channels_tool.py` (тесты `add`) | Рецепт: нет
  Читать: `app/common/targets.py`, `app/mcp/tools/channels.py` `_add`, `app/cli/import_channels.py`
  Готово, когда: `test_channels_tool.py`, `test_import_channels.py` зелёные | Документация: `app/common/CLAUDE.md`, реестр N23
- [x] 3.3 A5: `MATCHES` по `posts.norm` и индексу
  Файлы: `app/collector/dedup.py`, `tests/test_ads_dedup.py` | Что сделать: `MATCHES` берёт `p.norm`, кандидатов через `p.norm % q.norm` после `SET LOCAL pg_trgm.similarity_threshold = dup_similarity`, `_norm` в SQL больше не вычисляется; результаты тестов дублей те же. `_norm` в Python удалить, если больше не нужен.
  Образец: `tests/test_ads_dedup.py` (тесты перепечаток) | Рецепт: 8
  Читать: `dedup.py`, `store.py` `upsert_posts`, `tests/test_ads_dedup.py`
  Готово, когда: `test_ads_dedup.py`, `test_store.py`, `test_poll.py` зелёные | Документация: `app/collector/CLAUDE.md`, `collector.md` «Ads and duplicates», `RECIPES.md` п. 8, реестр A5
- [x] 3.4 N27: `status.UNREAD` от каналов
  Файлы: `app/mcp/tools/status.py`, `tests/test_status.py` | Что сделать: `UNREAD` от `channels` (`READABLE`) + `read_state` + `LATERAL` по `(channel_id, msg_id)`; результат, снапшоты и `test_volume_matches_fetch_new` без изменений. `channels.LIST` не трогать, если 3.7 не покажет Seq Scan.
  Образец: `tests/test_status.py` `test_full_snapshot` | Рецепт: 8
  Читать: `status.py` (`UNREAD`, `DUP_HIDDEN`, `POST_KEY`), `channels.py` `LIST`
  Готово, когда: `test_status.py`, `test_channels_tool.py` зелёные, снапшоты не менялись | Документация: `mcp-tools.md` («`status`»), реестр N27 (часть)
- [x] 3.5 A4: `SEARCH` по индексам
  Файлы: `app/mcp/tools/search.py`, `tests/test_search.py` | Что сделать: `base` не материализуется дважды — условия `tsv @@` и `<%` прямо по `posts` (отдельные подзапросы `exact`/`fuzzy` или `NOT MATERIALIZED`), так чтобы шли `posts_tsv_idx`, `posts_trgm_idx`; результаты тестов и снапшот те же.
  Образец: `tests/test_search.py` `test_snapshot`, `test_fuzzy_fill_up` | Рецепт: 8
  Читать: `search.py`, `tests/test_search.py`; концепция «`search`»
  Готово, когда: `test_search.py` зелёный | Документация: `app/mcp/CLAUDE.md` (−A4), `mcp-tools.md`, реестр A4
- [x] 3.6 N27: `mark_read` `before_date` по индексу; A6 запросы
  Файлы: `app/mcp/tools/mark_read.py`, `tests/test_mark_read.py` | Что сделать: ветка `before` — `LATERAL` на канал `READABLE`: последний пост старше даты через `posts_ch_date_idx` (см. «Допущения»); результаты тестов те же. Проверить, что `LINKS`, `ALSO`, `MERGE` используют `posts_dup_idx` (план — в отчёт).
  Образец: `tests/test_mark_read.py` `test_before_date_and_group` | Рецепт: 8
  Читать: `mark_read.py` `ADVANCE`; `fetch_new.py` `LINKS`, `posts.py` `ALSO`, `dedup.py` `MERGE`
  Готово, когда: `test_mark_read.py` зелёный | Документация: `mcp-tools.md`, реестр N27
- [x] 3.7 Тест планов запросов на объёме
  Файлы: `tests/test_query_plans.py`, `tests/CLAUDE.md`, `.github/workflows/ci.yml` (если нужен маркер) | Что сделать: фикстура: ~50 000 постов на 30 каналов (`generate_series`, тексты с повторами для trgm, часть дублей, альбомов), `read_state`, `ANALYZE`. `EXPLAIN` (без `ANALYZE`) констант `UNREAD`, `FRESH`, `SEARCH` (точный и нечёткий), `LINKS`, `ALSO`, `MERGE`, `MATCHES`, ветки `before` `ADVANCE`, `channels.LIST`: нет `Seq Scan on posts`. Время теста > ~20 s → маркер `slow`, запуск только в CI.
  Образец: образца нет (фикстуры БД — `tests/conftest.py`) | Рецепт: 8 (обновить: планы теперь проверяются этим тестом)
  Читать: `tests/conftest.py`, `tests/CLAUDE.md`, SQL-константы из списка
  Готово, когда: тест зелёный; Seq Scan найден → правка запроса в этой подзадаче или СТОП с вопросом | Документация: `tests/CLAUDE.md`, `RECIPES.md` п. 8, `app/collector/CLAUDE.md`/`app/mcp/CLAUDE.md` (−A5, −A6), реестр A6

## Пункт 4. Выдача MCP
Результат: части листаются без смешения и потерь, страницы полные, текст поста нельзя принять за структуру, резонанс честный. | Проверка пункта: полный набор и lint.

- [x] 4.1 N29: курсор хранит вид и фильтр
  Файлы: `app/common/cursor.py`, `app/mcp/tools/fetch_new.py`, `posts.py`, `mark_read.py`, тесты `test_refs.py`/`test_fetch_new.py`/`test_posts.py`/`test_mark_read.py` | Что сделать: падающие тесты: страница 2 `fetch_new(cursor)` без фильтра даёт только каналы части; другой фильтр → `bad_cursor`; `mark_read(cursor=<channel_posts>)` → `bad_cursor`; `channel_posts` с курсором fetch_new → `bad_cursor`; курсор до P5 (без `k`) работает как раньше. Затем по «Общим решениям» (`encode_cursor`/`read_cursor` с полями, проверка типов).
  Образец: `tests/test_fetch_new.py` `test_group_and_channels_filters`, `tests/test_mark_read.py` `test_group_limits_a_cursor` | Рецепт: 4 (cursor — контракт: старая форма принимается)
  Читать: файлы выше; концепция «`fetch_new`», «`mark_read`», «`channel_posts`»
  Готово, когда: тесты файлов зелёные | Документация: `app/common/CLAUDE.md` (контракт cursor), `mcp-tools.md`, концепция, `app/mcp/guide.md` (продолжение части — `fetch_new(cursor=…)`), реестр N29
- [x] 4.2 N28: квота по кругам
  Файлы: `app/mcp/tools/fetch_new.py`, `tests/test_fetch_new.py`, `tests/test_status.py` | Что сделать: падающий тест: часть из 2 каналов по 60 постов, квота 15 → страница заполнена до `page_chars`, а не 30 постами. `FRESH` без отсечения по квоте (или с запасом), раскладка кругами по «Общим решениям». `test_every_post_once_over_pages`, `test_order_and_quota`, `test_volume_matches_fetch_new` — зелёные (поправить ожидания, не поведение).
  Образец: `tests/test_fetch_new.py` `test_every_post_once_over_pages` | Рецепт: 4
  Читать: `fetch_new.py` (`FRESH`, `_channels`, `render`), `app/mcp/formatters.py` `Page`; концепция «`fetch_new`»
  Готово, когда: `test_fetch_new.py`, `test_status.py`, `test_mark_read.py` зелёные; снапшот изменён вместе с концепцией | Документация: концепция «`fetch_new`» (квота — на круг), `mcp-tools.md`, реестр N28
- [x] 4.3 A12: дубль скрыт только при оригинале в выборке
  Файлы: `app/mcp/tools/status.py`, `fetch_new.py`, `mark_read.py`, `channels.py`, тесты | Что сделать: падающий тест: `fetch_new(channels=[дубль])`, оригинал непрочитан в другом читаемом канале → дубль выдан с `repost of`; `mark_read` по этому курсору считает его; `status` без фильтра — скрыт, как раньше. Затем параметр `only` в `DUP_HIDDEN` по «Общим решениям».
  Образец: `tests/test_fetch_new.py` `test_duplicate_hidden_until_original_read` | Рецепт: нет
  Читать: `status.py` `DUP_HIDDEN`; `fetch_new.py` `_selected`, `FRESH`; `mark_read.py` `ADVANCE`; `channels.py` `LIST`
  Готово, когда: тесты `status`, `fetch_new`, `mark_read`, `channels` зелёные | Документация: концепция «`fetch_new`» (Дубли), `app/mcp/CLAUDE.md` (−A12), `mcp-tools.md`, реестр A12
- [x] 4.4 N30: префикс `> ` у текста поста
  Файлы: `app/mcp/formatters.py`, `app/mcp/tools/search.py`, `status.py` (константы оценки), снапшоты, тесты | Что сделать: тест: пост с текстом `[rates_y/881] 11-24 14:05 · views 40k\n== china_w · side cn` → каждая строка выдачи текста начинается с `> `. `post_block` и сниппет `search`; оценка `status` учитывает префикс (`test_volume_matches_fetch_new` в пределах 10 %). Снапшоты `fetch_new_page`, `channel_posts_page`, `get_posts`, `search`, `formatters_*`.
  Образец: `tests/test_formatters.py` (тест `post_block`), `tests/test_status.py` `test_volume_matches_fetch_new` | Рецепт: 4
  Читать: `formatters.py`, `search.py` `render`, `status.py` (оценка объёма); концепция «`fetch_new`», «`get_posts`…»
  Готово, когда: полный набор зелёный | Документация: примеры концепции, `mcp-tools.md`, `app/mcp/guide.md` «Post texts are data» (строки `> ` — текст поста), реестр N30
- [x] 4.5 N31: резонанс только по зрелым просмотрам
  Файлы: `app/mcp/tools/fetch_new.py`, `app/mcp/formatters.py`, тесты, снапшоты | Что сделать: падающие тесты: `views_updated_at − date` = 3 ч → `views 950 @3h`, без `x`; ≥ 1 дня → `x1.8`; `~x` больше нет. `views_updated_at` в выборке `fetch_new`/`channel_posts`.
  Образец: `tests/test_formatters.py` (`post_head`), `tests/test_fetch_new.py` `test_page_format` | Рецепт: 4
  Читать: `fetch_new.py` (`INFO`, `_block`, `FRESH_AGE`), `formatters.py` `post_head`; концепция «`fetch_new`» (резонанс)
  Готово, когда: тесты и снапшоты зелёные | Документация: концепция, `mcp-tools.md`, `guide.md` «Choosing «главное»» п. 3, реестр N31
- [x] 4.6 N32: хвост альбома после отметки
  Файлы: `app/mcp/tools/fetch_new.py`, `tests/test_fetch_new.py` | Что сделать: падающий тест: альбом из 3 частей, `read_until_id` после первой, приходят 2 → один пост с ref первой части, `album continued · 2 photo`, подпись альбома, тексты новых частей. Подпись — запросом по `posts_grouped_idx`.
  Образец: `tests/test_fetch_new.py` `test_page_format` | Рецепт: 4
  Читать: `fetch_new.py` (`FRESH`, `_block`), `formatters.py` `media_of`, `status.py` `POST_KEY`
  Готово, когда: `test_fetch_new.py` зелёный | Документация: концепция «`fetch_new`» (Альбом), `mcp-tools.md`, реестр N32
- [x] 4.7 N33: `status` без прохода и «to identify»
  Файлы: `app/mcp/tools/status.py`, `channels.py`, тесты, снапшоты `status_*`, `channels_list` | Что сделать: падающие тесты: пустой `last_pass` → `collector: no pass yet`; 2 неопознанных + 1 опознанный не-участник → `joins: 1 queued · 2 to identify · …`; `channels list` — `to identify`, место в очереди только у опознанных. Затем `QUEUED`/новый фрагмент `TO_IDENTIFY`, `_errors`, `_place`.
  Образец: `tests/test_status.py` `test_joins_line`, `tests/test_channels_tool.py` `test_list_queue_waits` | Рецепт: 4
  Читать: `status.py` (`QUEUED`, `_head`, `_errors`), `channels.py` (`LIST`, `_place`, `_queued`); концепция «`status`», «`channels`»
  Готово, когда: тесты и снапшоты зелёные | Документация: концепция, `mcp-tools.md`, реестр N33
- [x] 4.8 N34: нижняя граница `page_chars`
  Файлы: `app/common/state.py`, `app/common/errors.py`, `app/mcp/formatters.py` (или место чтения `page_chars`), тесты | Что сделать: падающий тест: `page_chars` = 100 → каждый листающий инструмент отвечает `ERROR server_error: …` (не ответ длиннее предела). `PAGE_MIN`, код `server_error` в `CODES` по «Общим решениям»; проверка в одном месте (помощник чтения `page_chars`).
  Образец: `tests/test_formatters.py` `test_page_cuts_an_oversized_first_block` | Рецепт: 2 (не ключ, а граница — описать), 3 (новый код)
  Читать: `state.py`, `errors.py`, `formatters.py` `Page`; `git grep -n page_chars app/`
  Готово, когда: полный набор зелёный | Документация: концепция «Общие правила» (код `server_error`), `app/common/CLAUDE.md`, реестр N34

## Пункт 5. Память
Результат: `memory_read` листается и называет неизвестные темы; повторы записей и карточек безопасны; ошибки пакета видны в журнале. | Проверка пункта: полный набор и lint.

- [x] 5.1 N36: `memory_read(skip)`
  Файлы: `app/mcp/tools/memory_read.py`, `tests/test_memory_read.py`, снапшоты `memory_read*`, `tests/test_mcp_transport.py` | Что сделать: падающие тесты: ответ не влез → строка `left N blocks, next: … skip=M`; повтор с `skip=M` даёт следующие блоки, все блоки ровно один раз; `skip<0` → `bad_args`. Удалить `TAIL_MAX`. Аргумент в `EVERY_TOOL`/схеме.
  Образец: `tests/test_memory_read.py` (тест `left`) | Рецепт: 3 (аргумент), 4
  Читать: `memory_read.py` (`render`, `memory_read`), `app/mcp/calllog.py` `TEXT_KEYS`; концепция «`memory_read`»
  Готово, когда: тесты файлов зелёные | Документация: концепция «`memory_read`», `memory.md`, `mcp-tools.md`, `guide.md` (вызов со `skip`), реестр N36 (и N17)
- [x] 5.2 N37: неизвестная тема
  Файлы: `app/mcp/tools/memory_read.py`, `remember.py`, `app/mcp/memory_common.py`, тесты | Что сделать: падающий тест: тема «Ставки ЦБ» при существующей «Ставка ЦБ» → `no such topic; similar: Ставка ЦБ`; без похожих — `no such topic`. `SIMILAR` переносится в `memory_common.py`, `remember` использует его же.
  Образец: `tests/test_remember.py` (тест `similar_topic`) | Рецепт: 4
  Читать: `memory_read.py` (`_topic`), `remember.py` (`SIMILAR`, `_topic`), `memory_common.py`
  Готово, когда: `test_memory_read.py`, `test_remember.py` зелёные | Документация: концепция «`memory_read`», `memory.md`, реестр N37
- [x] 5.3 N38, N3: повтор карточки; блокировка темы
  Файлы: `app/mcp/tools/memory_rewrite.py`, `tests/test_memory_rewrite.py` | Что сделать: падающие тесты: повтор того же `memory_rewrite(card)` → `OK: card already saved · <канал> · vN`, версий не прибавилось; другой текст со старой версией → `version_conflict`, как раньше. `kind=topic`: строка темы `FOR UPDATE` до сравнения со сводкой (тест: два соединения, второе ждёт и видит `summary already saved`).
  Образец: `tests/test_memory_rewrite.py` (тест `version_conflict`) | Рецепт: 4
  Читать: `memory_rewrite.py` (`_card`, `_topic`, `CARD`, `TOPIC_ID`); концепция «`memory_rewrite`»
  Готово, когда: тест зелёный | Документация: концепция, `memory.md`, `guide.md` (повтор безопасен), реестр N38, N3 (часть)
- [x] 5.4 N39, A14, N3: `remember` — savepoint, `ok`, заметки
  Файлы: `app/mcp/tools/remember.py`, `app/mcp/calllog.py`, тесты `test_remember.py`, `test_mcp_transport.py` | Что сделать: падающие тесты: ошибка БД во второй записи (подмена) → первая и третья сохранены, строка `2. ERROR server_error: … (<Class>)`; `tool_calls.ok` = false при любой строке `ERROR`; две одинаковые `note` параллельно → одна строка. Затем savepoint на запись (`conn.transaction()`), `ok` по «Общим решениям», `note` — `ON CONFLICT DO NOTHING` по `dossier_note_uq`.
  Образец: `tests/test_remember.py` `test_item_errors`, `tests/test_mcp_transport.py` `test_every_tool_logged` | Рецепт: 7
  Читать: `remember.py` (`save`, `_dossier`, `EXISTS`, `INSERT`), `calllog.py` `logged`; концепция «`remember`»
  Готово, когда: тесты зелёные | Документация: `app/mcp/CLAUDE.md` (Traps о частичном откате), `memory.md`, концепция, реестр N39, A14, N3
- [x] 5.5 A13: поля `remember` в схеме
  Файлы: `app/mcp/tools/remember.py`, `tests/test_mcp_transport.py` | Что сделать: тест: `tools/list` — у `items` есть `description` с полями каждого `type` (из `FIELDS`). `items: Annotated[list[dict[str, Any]], Field(description=<из FIELDS>)]` (см. «Допущения»); поведение ошибок не меняется.
  Образец: `tests/test_mcp_transport.py` `test_tools_and_annotations` | Рецепт: 3
  Читать: `remember.py` (`FIELDS`, `remember`), `app/mcp/server.py`
  Готово, когда: `test_mcp_transport.py`, `test_mcp_http.py`, `test_remember.py` зелёные | Документация: `mcp-tools.md`, реестр A13

## Пункт 6. Логи, безопасность, соединения
Результат: в логах нет текста psycopg, инвайты скрыты во всех формах, пул переживает рестарт Postgres, caddy не стартует без секрета. | Проверка пункта: полный набор и lint; `docker compose config` без `.env` работает.

- [ ] 6.1 N19: исключение инструмента без текста
  Файлы: `app/mcp/calllog.py`, `tests/test_mcp_transport.py` | Что сделать: падающий тест (caplog): нарушение `UNIQUE`/`CHECK` в инструменте → лог `tool <name> failed: <Class>` + кадры, нет `DETAIL` и значений строки; `tool_calls` `ok=false`; клиент — `isError`. Затем `logged`: запись как сейчас, `log.error(… trace(e))`, `raise RuntimeError(f"{tool} failed ({Class})") from None`.
  Образец: `tests/test_mcp_transport.py` `test_db_error_text_hidden` | Рецепт: нет
  Читать: `calllog.py` `logged`, `app/common/errors.py` `trace`
  Готово, когда: `test_mcp_transport.py` зелёный | Документация: `app/mcp/CLAUDE.md` (Invariants, −N19), `mcp-tools.md` «Call log», реестр N19
- [ ] 6.2 N40: `+HASH` и `tg://join?invite=` в журнале
  Файлы: `app/mcp/calllog.py`, `tests/test_mcp_transport.py` | Что сделать: падающий тест `strip_texts`: `+AbCdEfGhIj12` (в начале строки или после пробела) и `tg://join?invite=H` в любых аргументах → `<hidden>`; `C++`, `+7 999` не трогаются. Расширить `INVITE_RE`.
  Образец: `tests/test_mcp_transport.py` `test_strip_texts` | Рецепт: 1 (секрет не в журнале)
  Читать: `calllog.py`, `app/common/targets.py` (`HASH`, `invite_hash`)
  Готово, когда: тест зелёный | Документация: `app/mcp/CLAUDE.md`, реестр N40
- [ ] 6.3 N41: проверка соединений пула
  Файлы: `app/common/db.py`, `tests/test_migrate.py` (или новый тест в `tests/test_store.py`) | Что сделать: падающий тест: соединение пула убито `pg_terminate_backend` → следующий `pool.connection()` работает. `make_pool(..., check=AsyncConnectionPool.check_connection)`.
  Образец: тесты `make_pool` в `tests/test_migrate.py` | Рецепт: нет
  Читать: `app/common/db.py`, `docs/architecture/mcp-tools.md` «DB pool»
  Готово, когда: полный набор зелёный | Документация: `mcp-tools.md` «DB pool», `app/common/CLAUDE.md`, реестр N41
- [ ] 6.4 A20: caddy не стартует с коротким секретом
  Файлы: `docker-compose.yml`, `docs/architecture/deploy.md`, `ops/CLAUDE.md` | Что сделать: `entrypoint` по «Общим решениям» (команда caddy — как в образе `caddy:2.11.9`). Проверки: `docker compose config` без `.env` проходит; `MCP_PATH_SECRET=short docker compose --profile prod run --rm caddy` выходит с кодом ≠ 0 и понятным сообщением; с длинными секретами — `caddy validate`.
  Образец: образца нет | Рецепт: нет
  Читать: `docker-compose.yml` `caddy`, `Caddyfile`, `ops/deploy.sh` (`SECRETS`, `SECRET_MIN`), `deploy.md` «Compose services», «Checking the Caddyfile»
  Готово, когда: проверки выше выполнены, вывод в отчёте | Документация: `deploy.md`, `ops/CLAUDE.md`, концепция «Доступ к MCP», реестр A20

## Пункт 7. Ops и документы
Результат: деплой не копит образы, ожидание здоровья предсказуемо, восстановление на новом VPS расписано, правила guide согласованы с P5. | Проверка пункта: `bash -n` изменённых скриптов; полный набор и lint.

- [ ] 7.1 N42–N44: `deploy.sh`, healthcheck, `restore.sh`
  Файлы: `ops/deploy.sh`, `ops/restore.sh`, `docker-compose.yml` | Что сделать: `deploy.sh` после успешного `up --wait` — `docker image prune -f`; `collector` healthcheck — `start_interval: 5s`; `restore.sh` — успешный `pg_restore` и не-healthy сервисы → «restore done; services not healthy: see docker compose ps / logs», ошибка `pg_restore` сообщается первой.
  Образец: `ops/login.sh` (сообщения и коды выхода) | Рецепт: нет
  Читать: `ops/deploy.sh`, `ops/restore.sh`, `docker-compose.yml`, `ops/CLAUDE.md`
  Готово, когда: `bash -n` обоих скриптов, `docker compose config` | Документация: `ops/CLAUDE.md`, `deploy.md`, реестр N42–N44
- [ ] 7.2 N45, A23: CHECKLIST
  Файлы: `docs/CHECKLIST.md` | Что сделать: (а) раздел «Восстановление на новом VPS» (шаги из запроса, что теряется и что нет, вход другим аккаунтом → ошибки каналов, исправленные в 2.4/2.5); (б) после создания `.env` — сохранить его в менеджер паролей; (в) `HEALTHCHECK_URL` обязательный; внешний HTTP-монитор `https://mcp.<домен>/` (ожидается 404, срок сертификата); Docker Engine ≥ 25.
  Образец: раздел «Регулярно» CHECKLIST | Рецепт: нет
  Читать: `docs/CHECKLIST.md`, `ops/restore.sh`, `ops/server-setup.sh` (шапка), `docs/architecture/deploy.md`
  Готово, когда: `git diff` только CHECKLIST | Документация: реестр N45, A23 (часть: мониторинг; рост таблиц не закрыт)
- [ ] 7.3 N46: guide — одна часть, один чат; курсоры и `skip`
  Файлы: `app/mcp/guide.md`, `tests/snapshots/guide_all*.txt`, `docs/architecture/guide.md` | Что сделать: «digest»: после «дальше» предложить новый чат (`status` построит план заново); продолжение части — `fetch_new(cursor=…)` (фильтр в курсоре), `mark_read` — только с курсором `fetch_new`; `memory_read` — `skip`. Сверить, что правки 2.2, 4.x, 5.x в guide не противоречат друг другу.
  Образец: раздел «Order of calls» `guide.md` | Рецепт: 4 (снапшот guide)
  Читать: `app/mcp/guide.md`, концепция «Разделы `guide`», «Формат обзора»
  Готово, когда: `test_guide.py` зелёный | Документация: `docs/architecture/guide.md`, концепция «Сценарии» при необходимости, реестр N46
- [ ] 7.4 Сверка документов и итог
  Файлы: реестр, папочные `CLAUDE.md`, корневой `CLAUDE.md` (размер кода в «Simplicity», «Project state») | Что сделать: каждая находка N20–N46 (кроме N35) и A4, A5, A6, A12–A15, A17, A20, N3, N19 имеет приписку «исправлено в P5»; Known issues без закрытых ID; размер `app/`, `tests/` пересчитан; полный набор, lint, миграции на чистой БД.
  Образец: подзадача 3.3 плана P4 | Рецепт: нет
  Читать: реестр, `git log --oneline main..`
  Готово, когда: «Готово, когда (весь план)» | Документация: перечисленные

## Готово, когда (весь план)
Полный набор тестов и lint зелёные (корневой `CLAUDE.md` «Commands»); миграции применяются на чистой БД; `git diff main` сверен с Hard rules и инвариантами; реестр, концепция, `guide.md`, папочные `CLAUDE.md`, `docs/architecture/` и CHECKLIST согласованы с кодом; в отчёте — строки добавлено/удалено по подзадачам и причины роста.

## Вопросы автору (не реализуется в P5)
1. N35: делать страницы для `status`, `channels list`, `remember` или зафиксировать «обрезка `[cut, N]`» в Hard rule 8 и концепции?
2. `PAGE_MIN` — константа кода, а не ключ `state` (это проверка значения); если нужен ключ — сказать до 4.8.
3. A13 через `pydantic.Field` (уже в `uv.lock` как зависимость `mcp`, без правки `pyproject.toml`) — допустимо?
4. Упрощения: план частей → «часть = K страниц» (`parts.py`); одно SQL-представление видимых строк темы вместо трёх копий; удалить `state.guide` + `ops/guide.sh`; отказ от динамического скрытия дублей; удаление `echo` после замеров 1.11.
5. Продукт: автовыбор режима в `status` (обычный день ~600 постов не влезает в 3 части `full`); один инструмент `commit` вместо `remember` + `memory_rewrite` + `mark_read`; не повторять текст обзора в `mark_read` (A3); поле `stance` у записей и чтение свёрнутых записей за период.
6. HMAC-подпись курсора (пост может подсунуть курсор для `mark_read`; `LEAST` ограничивает ущерб).
7. A21 (текст опросов, скрытые ссылки); rate-limit тяжёлых запросов MCP; срок хранения `tool_calls`/`digests` (A23, остаток).

## Риски
- N31: просмотры обновляются раз в `recheck_hours` (6 ч) — у постов дневного обзора (моложе суток) почти никогда не будет `xN.N`, только `@Nh`. Резонанс в обычном обзоре фактически исчезает; `guide.md` должен это объяснить.
- 3.7: на 50 тыс. строк планировщик может законно выбрать Seq Scan (нечёткий поиск с частым словом, `MATCHES` с широким окном) — тест станет хрупким; тогда подзадача фиксирует план в отчёте и спрашивает автора, а не подгоняет `enable_seqscan`.
- 3.1: `norm` как сохраняемый столбец переписывает `posts` и удваивает объём текста; выражение должно в точности совпасть с `_norm`, иначе дубли разойдутся со старыми.
- 4.1: курсор растёт на фильтр (до 30 id) — учтено в `bound` заголовка `Page`; курсоры до P5 без фильтра остаются «как раньше» со смешением частей до их истечения.
- 4.2 + 4.4 + 4.5 меняют один снапшот `fetch_new_page` трижды — порядок подзадач фиксирован, каждая обновляет концепцию вместе со снапшотом.
- 2.5: при `ChatInvite` без `Peek` `ImportChatInviteRequest` уходит до `_save` — один лишний пишущий вызов на дубль; не исправляется.
- 6.4: `entrypoint` caddy зависит от команды образа; при смене версии образа сверить.
- Объём: ~37 подзадач, рост кода ожидается в `fetch_new.py` (круги, альбом), `joins.py`, тестах; удаления — `TAIL_MAX`, `_norm` в SQL, дубль `SIMILAR`.

## Отчёт
(после пункта и в конце: подзадачи → коммиты, проверено, упрощено, сомнения)
