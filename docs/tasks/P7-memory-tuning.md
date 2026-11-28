# P7 — доработка памяти каналов: лимиты, дедуп remember, refs_only, пропуски id, пометки картинок

Ветка: task/P7-memory-tuning

## Цель
Память spydell_finance уже 35 157/40 000 (status 29.11.2026): поднять лимиты досье и карточки; дать
`remember` вторую запись по тому же посту в теме вместо молчаливого «already saved»; дать
`memory_read(refs_only=true)` для изучения канала без дублей; показывать в `status` свежие пропуски id;
помечать картинки в rich-постах; обновить guide под всё это. README и новый CHANGELOG.

## Контекст
- Корневой `CLAUDE.md` (Hard rules 5–8, инварианты), `docs/RECIPES.md` 1, 2, 3, 4, 7, 8.
- Концепция `docs/spec/concept-v2.md`: «Решения» (стр. 19, F1), «База данных» (DDL `dossier_ref_uq`, «Ключи `state`» стр. 280), «Общие правила» (коды, стр. 295), «`status`», «`memory_read`», «`remember`» (стр. 443–470), «`memory_rewrite`», «Память» (таблица, шаблон, «Сжатие»), «Сценарии», «Что ещё открыто» (стр. 786).
- Темы: `docs/architecture/memory.md`, `database.md`, `mcp-tools.md`, `guide.md`, `collector.md`.
- Код: `app/common/state.py` `DEFAULTS`; `app/common/errors.py` `CODES`; `app/mcp/tools/remember.py` (`EXISTS`, `INSERT`, `_dossier`, `_limits`); `app/mcp/tools/memory_read.py` (`render`, `POST_OF`); `app/mcp/tools/status.py` (`_memory`, `render`); `app/mcp/tools/memory_rewrite.py` `SHORTEN`, `TOPIC_ID`; `app/cli/memory.py` `DROP_REPEATS`; `app/collector/normalize.py` `_block`, `MEDIA_BLOCKS`; `db/migrations/003_memory.sql` `dossier_ref_uq`.
- **Разбор пропусков spydell_finance (п.5 запроса), сделан при планировании через MCP:** 10204, 10208, 10212, 10216, 10220, 10226–10228, 10232 не хранятся вовсе (`get_posts` → `unknown_ref`), а не скрыты. Все стоят сразу после утреннего поста дня — слот рекламы. Живой пример: 10294 (26.11, собран вживую) хранится с пометкой `ad` и в `channel_posts` скрыт. Октябрь загружен историей при подключении (все 3 канала подключены за последние 24 ч, `joins … 3/15 in 24 h`), а `GetHistory` удалённых сообщений не отдаёт. Вывод: это реклама, удалённая автором до загрузки истории (плюс, возможно, служебные сообщения — закрепы); ошибки коллектора не видно. Пустые сообщения коллектор пишет в лог (`blank message … dropped`) — проверка лога в СТОП 6.5.

## Общие решения
- Лимиты (`state.DEFAULTS` = концепция «Ключи `state`»): `card_max` 3500→**4500**, `dossier_channel_max` 40000→**100000**, `dossier_warn` 36000→**90000**; `head_max` 800, `topic_soft` 4500, `topic_max` 6000, `entry_max` 400 — без изменений. Строка `status` `memory: … · <канал> dossier X/100 000` уже есть (`status._memory`) — меняются только числа.
- `SHORTEN["text"]` в `memory_rewrite`: «Fold old journal lines into the line, keep at most 9 theses».
- Новые ключи `state`: `ref_entries_max` = 2 (строк досье на один пост в теме канала), `gap_days` = 7 (окно строки `gaps`).
- Новый код ошибки `ref_limit` (`CODES` + список концепции «Общие правила»).
- Миграция `db/migrations/006_dossier_text_dedup.sql`: `DROP INDEX dossier_ref_uq;` + `CREATE UNIQUE INDEX dossier_ref_text_uq ON dossier (COALESCE(channel_id, 0), topic_id, post_id, md5(text)) WHERE post_id IS NOT NULL;` Ключ без `kind` (как в запросе). Новый индекс слабее старого → все существующие строки ему удовлетворяют; карточки не затронуты.
- `remember` для `entry`/`shift` (после всех проверок полей, в порядке):
  1. тема существует → `SELECT 1 FROM topics WHERE id = %s FOR UPDATE` (сериализует параллельные записи темы, как `memory_rewrite` `TOPIC_ID`);
  2. повтор = строка с тем же каналом, темой, постом и `text` (заметка — как сейчас, тема + текст) → `<kind> already saved`, ничего не пишется;
  3. строк этого канала+темы+поста (любой `kind`) уже ≥ `state.ref_entries_max` → `ERROR ref_limit: <ref> already has 2 rows in <тема> of <канал>. Add the new point to one of them via a topic summary (memory_rewrite kind=topic), or cite another post`;
  4. дальше `topic_full` и вставка как сейчас (`ON CONFLICT DO NOTHING`: арбитры `dossier_ref_text_uq`, `dossier_note_uq`).
- `memory_read(refs_only: bool = False)`: вместо карточки/индекса — один блок на канал:
  ```text
  # spydell_finance · refs · 42 refs in 7 topics
  - Нефть: 10225, 10229
  - Ставка ЦБ: 10109, 10114, 10260
  - Прогнозы: 10203, 10231
  ```
  Ссылки = посты всех строк `entry`/`shift` досье канала (свёрнутые сводкой тоже: строки остаются в БД), уникальные в теме, по `msg_id`; темы по названию; последняя строка `- Прогнозы:` — посты прогнозов канала (если есть). В канале — только номера (Hard rule 5: всё — посты этого канала); в `_global` — полные ref (`econ_x/4512`). Пусто → `# <канал> · refs · 0 refs`. С `refs_only=true` передан `index=true`, `topics`, `forecasts≠none` или `digests>0` → `bad_args`; `card` игнорируется. Страницы и `skip` — как у остальных блоков.
- Строка `status` после `errors:`: `gaps 7d: 3 missing ids · spydell_finance 2 · multievan 1` (до 3 каналов, дальше `· +N channels`), без пропусков — `gaps 7d: none`. Пропуски канала = `max(msg_id) − min(msg_id) + 1 − count(*)` по хранимым постам (реклама и удалённые тоже хранятся — не пропуск) с `date ≥ now − gap_days`, SQL `GAPS` через `LATERAL` на канал (индекс `posts_ch_date_idx`).
- Пометка картинок rich-поста: блок из `MEDIA_BLOCKS` даёт строку `[photo]` / `[video]` / `[audio]` / `[document]` / `[embed]` / `[map]` (по типу блока), подпись — как сейчас, следом. Медиа по-прежнему не хранится. Старые посты получат пометки после `ops/refetch.sh DAYS` (upsert обновляет `text`).

## Допущения
- Лимит 2 строки на ref считается по всем видам (`entry`+`shift` вместе) — ответ автора. `topic-merge` может дать > 2 строк на ref: лимит только в `remember`, БД его не держит.
- Дедуп по `md5(text)` хранимого (stripped) текста: разный регистр/пробелы внутри — уже разные записи.
- `gaps` — информационная строка, не ошибка: окно 7 дней (ответ автора), считает и служебные сообщения (закрепы и т.п.), которые коллектор не хранит по концепции.
- Картинки (п.6 запроса): по решению автора — без хранения и OCR, только пометка в тексте; у обычных постов пометка уже есть в шапке (`photo`, `album 3 photo`).
- `CHANGELOG.md` в репозитории нет — создаётся (русский, человеческий документ).
- На сервере значения `state` могут быть переопределены строками в таблице — тогда новые умолчания не применятся; проверка в СТОП 6.5.

## Чего не делать
- Не хранить медиа, не добавлять OCR, новые вызовы Telegram и зависимости.
- Не менять `topic_soft`/`topic_max`/`head_max`/`entry_max`, форматы `ref` и `cursor`.
- Не писать строки `state` миграцией (рецепт 2); не править применённые миграции 001–005.
- Не добавлять инструментов (число инструментов не меняется).

## Пункт 1. Новые лимиты памяти
Результат: досье до 100 000 (предупреждение с 90 000), карточка до 4 500; ответы, снимки и документы с новыми числами. | Проверка пункта: полный набор тестов и lint зелёные; `grep -rn "40 000\|36 000\|3500" app docs/architecture` не находит лимитов памяти.
- [x] 1.1 Умолчания лимитов
  Файлы: `app/common/state.py`, `docs/spec/concept-v2.md` (строка «Ключи `state`», 280), `docs/architecture/database.md` («`state` keys») | Что сделать: `card_max` 4500, `dossier_channel_max` 100000, `dossier_warn` 90000 в `DEFAULTS` и в списке концепции; таблица ключей в `database.md`.
  Образец: `tests/test_schema.py` `test_defaults_cover_concept_keys`, `test_state_defaults_and_set` | Рецепт: 2
  Читать: `app/common/CLAUDE.md` «Contracts», `docs/RECIPES.md` 2
  Готово, когда: `tests/test_schema.py` зелёный (корневой CLAUDE.md «Commands») | Документация: `database.md`
- [x] 1.2 Ответы и снимки с новыми лимитами
  Файлы: `app/mcp/tools/memory_rewrite.py` (`SHORTEN`), `app/mcp/tools/remember.py`, `app/mcp/tools/status.py`, `app/mcp/tools/memory_read.py` (docstring-примеры), `tests/snapshots/status_empty.txt`, `status_full.txt`, `status_plan.txt`, `memory_rewrite.txt`, `tests/test_remember.py`, `tests/test_memory_rewrite.py`, концепция «`status`», «`remember`», «`memory_rewrite`» (примеры с 40 000/36 080/3500) | Что сделать: `SHORTEN["text"]` → «… keep at most 9 theses»; тест `too_long` карточки на 4501; снимки обновить `UPDATE_SNAPSHOTS=1` вместе с примерами концепции; ожидания `dossier_near_limit …/100 000`.
  Образец: `tests/test_status.py` `test_full_snapshot`, `tests/test_memory_rewrite.py` (тест `too_long`) | Рецепт: 4, 7
  Читать: `docs/architecture/memory.md` «`memory_rewrite`», `tests/CLAUDE.md`
  Готово, когда: `tests/test_status.py`, `test_remember.py`, `test_memory_rewrite.py`, `test_memory_read.py` зелёные | Документация: нет (концепция — в этой же подзадаче)
- [x] 1.3 Документы с новыми числами
  Файлы: `docs/spec/concept-v2.md` (стр. 19 «Решения» F1, таблица «Память» стр. 518, «Сжатие» стр. 562, «Что ещё открыто» стр. 786), `docs/architecture/memory.md`, `docs/architecture/mcp-tools.md`, `docs/architecture/guide.md` (числа memory), `app/common/CLAUDE.md` (если есть числа) | Что сделать: 3500→4500, 40 000→100 000, 36 000→90 000; guide.md не трогать (п.5).
  Образец: образца нет | Рецепт: 7 (документы)
  Читать: нет
  Готово, когда: lint зелёный; `grep -rn "40 000\|36 000\|3500" docs/architecture docs/spec/concept-v2.md` — только не о памяти (страница 40 000) | Документация: перечисленные

## Пункт 2. remember: разные тексты по одному посту, `ref_limit`
Результат: вторая запись с другим текстом по тому же посту в теме сохраняется, точный повтор — `already saved`, третья — `ERROR ref_limit`. | Проверка пункта: полный набор зелёный; миграция применяется на чистой БД (весь набор мигрирует шаблон).
- [x] 2.1 Миграция 006: уникальность с текстом
  Файлы: `db/migrations/006_dossier_text_dedup.sql`, `tests/test_schema.py`, `docs/architecture/database.md`, `db/migrations/CLAUDE.md`, концепция «База данных» (DDL `dossier_ref_uq` → `dossier_ref_text_uq`) | Что сделать: SQL из «Общих решений»; тест: две строки одного поста с разными текстами в теме — можно, с тем же текстом — `UniqueViolation`, `entry` и `shift` с одинаковым текстом — `UniqueViolation`.
  Образец: `tests/test_schema.py` `test_dossier_checks`, `test_cards_checks_unique_and_history` | Рецепт: 1
  Читать: `db/migrations/CLAUDE.md`, `db/migrations/003_memory.sql`, `005_review_fixes.sql`
  Готово, когда: `tests/test_schema.py`, `tests/test_migrate.py`, `tests/test_remember.py` зелёные | Документация: `database.md`, `db/migrations/CLAUDE.md`
- [x] 2.2 Код `ref_limit` и ключ `ref_entries_max`
  Файлы: `app/common/errors.py` (`CODES`), `app/common/state.py`, концепция («Общие правила» коды, «Ключи `state`»), `docs/architecture/database.md`, `app/common/CLAUDE.md` («Contracts»: `remember` r `ref_entries_max`) | Что сделать: добавить код и ключ (= 2).
  Образец: `tests/test_schema.py` `test_defaults_cover_concept_keys`; тест кодов против концепции (`grep -n CODES tests/`) | Рецепт: 2, 3 (новый код)
  Читать: `docs/RECIPES.md` 2, 3
  Готово, когда: `tests/test_schema.py` и тест кодов зелёные | Документация: `database.md`, `app/common/CLAUDE.md`
- [x] 2.3 `remember`: дедуп по тексту, лимит на ref
  Файлы: `app/mcp/tools/remember.py` (`EXISTS`, новый SQL счёта и блокировки темы, `_dossier`, `_limits`, docstring), `tests/test_remember.py`, `tests/snapshots/remember.txt` | Что сделать: порядок из «Общих решений»; тесты: вторая запись с другим текстом → `entry saved`; точный повтор → `already saved`; третья → `ref_limit`; `entry`+`shift` по одному ref = 2, третья → `ref_limit`; повтор не упирается в `ref_limit`/`topic_full`; параллельные разные тексты (два соединения, как `test_…note…` N3) дают ≤ 2 строк.
  Образец: `_dossier` + `tests/test_remember.py` `test_item_errors` и параллельный тест заметки (стр. ~243) | Рецепт: 7
  Читать: `app/mcp/CLAUDE.md` «Traps» (savepoint на элемент), `docs/architecture/memory.md` «`remember`»
  Готово, когда: `tests/test_remember.py`, `tests/test_memory_common.py` зелёные | Документация: `memory.md` («No duplicates», «`remember`» Repeat), концепция «`remember`» (стр. 455: повтор = канал+тема+ref+текст, ≤ 2 на ref, `ref_limit`), `app/mcp/CLAUDE.md` (`remember`, Invariants)
- [x] 2.4 `topic-merge` по новому ключу
  Файлы: `app/cli/memory.py` (`DROP_REPEATS`: повтор = тот же канал, пост и текст, без `kind`), `tests/test_cli_memory.py`, `app/cli/CLAUDE.md`, `docs/architecture/memory.md` (SSH `topic-merge`) | Что сделать: строки с разным текстом по одному посту переезжают, одинаковые — удаляются; тест на оба случая.
  Образец: тест `topic-merge` в `tests/test_cli_memory.py` (`grep -n merge`) | Рецепт: 1 (читатели таблицы)
  Читать: `app/cli/CLAUDE.md`
  Готово, когда: `tests/test_cli_memory.py` зелёный | Документация: `app/cli/CLAUDE.md`, `memory.md`

## Пункт 3. `memory_read(refs_only=true)`
Результат: Claude получает список уже использованных постов по темам без текстов. | Проверка пункта: полный набор зелёный; снимок `memory_read_refs.txt` совпадает с примером концепции.
- [x] 3.1 Блок ссылок в `memory_read`
  Файлы: `app/mcp/tools/memory_read.py` (аргумент `refs_only` в `render` и `memory_read`, SQL `REFS`, `_refs`, проверки `bad_args`, docstring ≤ 200 знаков), `tests/test_memory_read.py`, `tests/snapshots/memory_read_refs.txt` | Что сделать: формат из «Общих решений»; тесты: канал, `_global` (полные ref), свёрнутые сводкой строки входят, повтор ref в теме один раз, прогнозы, пустой канал, `bad_args` на сочетания, `skip`.
  Образец: `_index` + `tests/test_memory_read.py` снимковый тест (`grep -n snapshot`) | Рецепт: 3, 4
  Читать: `docs/architecture/memory.md` «`memory_read`», `app/mcp/CLAUDE.md`
  Готово, когда: `tests/test_memory_read.py` зелёный | Документация: концепция «`memory_read`» (пример блока), `memory.md`
- [x] 3.2 Аргумент в контрактах инструментов
  Файлы: `tests/test_mcp_transport.py` (`test_tools_and_annotations` — имена аргументов `memory_read`, `EVERY_TOOL`), `docs/architecture/mcp-tools.md`, `app/mcp/CLAUDE.md` (`memory_read`), концепция «Инструменты» (строка `memory_read`) | Что сделать: добавить `refs_only`; `TEXT_KEYS` не трогать (bool).
  Образец: `tests/test_mcp_transport.py` `test_tools_and_annotations` | Рецепт: 3
  Читать: `docs/RECIPES.md` 3
  Готово, когда: `tests/test_mcp_transport.py`, `tests/test_mcp_http.py` зелёные | Документация: `mcp-tools.md`, `app/mcp/CLAUDE.md`

## Пункт 4. Пропуски id в `status`
Результат: `status` показывает пропуски id за 7 дней по каналам. | Проверка пункта: полный набор зелёный; план `GAPS` без `Seq Scan on posts`.
- [x] 4.1 Ключ `gap_days`
  Файлы: `app/common/state.py`, концепция «Ключи `state`», `docs/architecture/database.md`, `app/common/CLAUDE.md` (`status` r `gap_days`) | Что сделать: `gap_days` = 7.
  Образец: `tests/test_schema.py` `test_defaults_cover_concept_keys` | Рецепт: 2
  Читать: `docs/RECIPES.md` 2
  Готово, когда: `tests/test_schema.py` зелёный | Документация: `database.md`, `app/common/CLAUDE.md`
- [x] 4.2 Строка `gaps` в `status`
  Файлы: `app/mcp/tools/status.py` (SQL `GAPS`, `_gaps`, место после `errors:`, docstring), `tests/test_status.py`, `tests/snapshots/status_*.txt`, концепция «`status`» (пример), `docs/architecture/mcp-tools.md`, `app/mcp/CLAUDE.md` | Что сделать: формат из «Общих решений»; тесты: пропуски внутри окна, старше окна не считаются, реклама/удалённые не пропуск, > 3 каналов → `+N channels`, нет пропусков → `none`.
  Образец: `_errors` + `tests/test_status.py` `test_full_snapshot` | Рецепт: 4
  Читать: `app/mcp/CLAUDE.md` «Traps» (`NAME` с алиасом `c`)
  Готово, когда: `tests/test_status.py` зелёный | Документация: `mcp-tools.md`, `app/mcp/CLAUDE.md`, концепция
- [x] 4.3 План запроса `GAPS`
  Файлы: `tests/test_query_plans.py`, `docs/RECIPES.md` 8 (список тяжёлых мест) | Что сделать: добавить `status.GAPS`; при `Seq Scan on posts` — переписать запрос (`LATERAL` по каналу), не `enable_seqscan`; план назвать в отчёте.
  Образец: проверка `status.UNREAD` в `tests/test_query_plans.py` | Рецепт: 8
  Читать: `docs/RECIPES.md` 8
  Готово, когда: `tests/test_query_plans.py` зелёный | Документация: `RECIPES.md`

## Пункт 5. Пометки картинок в rich-постах
Результат: в тексте rich-поста на месте картинки — строка `[photo]` (и т.п.) с подписью. | Проверка пункта: `tests/test_normalize.py` и полный набор зелёные.
- [x] 5.1 Метки медиа-блоков в `rich_text`
  Файлы: `app/collector/normalize.py` (`_block` для `MEDIA_BLOCKS`, имя метки из типа блока, docstring), `tests/test_normalize.py` | Что сделать: формат из «Общих решений»; тесты: фото с подписью и без, коллаж (метка на каждый элемент), видео; пустой rich без текста, но с фото — по-прежнему `media_kind photo`.
  Образец: `rich_text` + его тесты в `tests/test_normalize.py` (`grep -n rich`) | Рецепт: нет
  Читать: `app/collector/CLAUDE.md`, `docs/architecture/collector.md` (rich-посты)
  Готово, когда: `tests/test_normalize.py`, `tests/test_ads_dedup.py` зелёные | Документация: `app/collector/CLAUDE.md`, `collector.md`, концепция «Что сохраняется» (стр. 100)
- [x] 5.2 Пометки в выдаче: проверка сквозь `get_posts`
  Файлы: `tests/test_posts.py` | Что сделать: тест: пост с `[photo]` в тексте показывается в `get_posts` как строка `> [photo]` (данные, не разметка); код не менять, если тест зелёный.
  Образец: `tests/test_posts.py` снимковый тест `get_posts` | Рецепт: нет
  Читать: `app/mcp/formatters.py` `post_block`
  Готово, когда: `tests/test_posts.py` зелёный | Документация: нет

## Пункт 6. Guide, README, CHANGELOG и живая проверка
Результат: Claude знает новые лимиты, шаблон карточки, `refs_only`, параллельное изучение, `gaps` и `[photo]`; документы обновлены. | Проверка пункта: полный набор и lint зелёные; `tests/test_guide.py` зелёный.
- [x] 6.1 Guide `memory`
  Файлы: `app/mcp/guide.md` (раздел `memory`), концепция «Память» (таблица «Линия ≤ 9 тезисов», шаблон карточки, «Сжатие»), `docs/architecture/guide.md` | Что сделать: «Levels and limits»: card ≤ 4500, dossier warns at 90 000 of 100 000; шаблон: «Линия (≤ 9 тезисов)» с подблоками (в guide — `#### ИИ` / `#### Макро` с пометкой «в карточке это `###`», т.к. файл режется по `## `), журнал ≤ 10 строк; «Line: ≤ 9 theses, may be split into sub-blocks by subject»; сжатие — записи старше ~90 дней; подсказка «a topic over ~4.5k: better split it into two topics than let it grow»; «Dossier near 100 000 → …». Никакая строка не начинается с `## `.
  Образец: текущий раздел `memory` | Рецепт: 7
  Читать: `docs/architecture/guide.md`
  Готово, когда: `tests/test_guide.py` зелёный | Документация: `docs/architecture/guide.md` (числа, размеры разделов)
- [x] 6.2 Guide `channel`
  Файлы: `app/mcp/guide.md` (раздел `channel`), концепция «Сценарии» (изучение канала, «дай всё»), `docs/architecture/guide.md` | Что сделать: «Studying»: шаг 1 + `memory_read(channels=["x"], refs_only=true)` — не писать записи по уже использованным постам (разрешено ≤ 2 строк на пост в теме, `ref_limit`); архив > 50 постов → параллельные read-only агенты по периодам (`channel_posts(since, until)`), каждый возвращает JSON записей `{"type","topic","text","ref"}` без вызовов записи; пишет только главный чат одним `remember`; бюджет ~3–4k знаков на тему. «Дай всё»: полное досье до 100k ≈ 35–40k токенов, читать частями через `skip`, предупредить пользователя заранее.
  Образец: текущий раздел `channel` | Рецепт: 3 (guide-места нового аргумента)
  Читать: `docs/architecture/guide.md`, `docs/architecture/mcp-tools.md` (`memory_read`)
  Готово, когда: `tests/test_guide.py` зелёный | Документация: `docs/architecture/guide.md`
- [x] 6.3 Guide `digest` и `deep`
  Файлы: `app/mcp/guide.md` (`digest`: `status` строка `gaps 7d` — пропуски id, обычно удалённая реклама или служебные сообщения, не ошибка; много у одного канала → упомянуть в служебной строке; `ref_limit` в «Errors»; `deep`: `[photo]` в тексте / `photo`, `album` в шапке — ключевые цифры могут быть на картинке: сказать и дать ссылку на пост), `docs/architecture/guide.md` | Что сделать: по 1–2 строки, без раздувания раздела `digest` (уже сверх цели).
  Образец: «Errors» в разделе `digest` | Рецепт: 4 (примеры формата в guide)
  Читать: `docs/architecture/guide.md`
  Готово, когда: `tests/test_guide.py` зелёный | Документация: `docs/architecture/guide.md`
- [x] 6.4 README, CHANGELOG, CHECKLIST, состояние проекта
  Файлы: `README.md`, `CHANGELOG.md` (новый, русский: раздел «P7 — 2026-11-29»: лимиты, дедуп/`ref_limit`, `refs_only`, `gaps`, `[photo]`, миграция 006; ниже кратко P1–P6 по `docs/tasks/STATUS.md`), `docs/CHECKLIST.md` «Открытые шаги», корневой `CLAUDE.md` «Project state», `docs/CLAUDE.md` «Files» (CHANGELOG) | Что сделать: шаги автора после деплоя: `ops/guide.sh clear` (если задан `state.guide`); `SELECT key, value FROM state WHERE key IN ('card_max','dossier_channel_max','dossier_warn')` — строки перекрывают новые умолчания, удалить их вручную; по желанию `ops/refetch.sh 30` для пометок `[photo]` в старых постах.
  Образец: образца нет | Рецепт: нет
  Читать: `docs/CLAUDE.md`, `docs/CHECKLIST.md`
  Готово, когда: lint зелёный | Документация: перечисленные
- [ ] 6.5 **СТОП** — деплой и живая проверка (шаг автора)
  Файлы: нет | Что сделать: автор мержит и деплоит; шаги 6.4 из CHECKLIST; `docker compose logs collector | grep "blank message"` — есть ли пустые сообщения spydell_finance (подтвердить разбор пропусков); в claude.ai: `status()` показывает `dossier …/100 000` и `gaps 7d`, `memory_read(channels=["spydell_finance"], refs_only=true)`, вторая запись по тому же посту в `remember`.
  Образец: нет | Рецепт: нет
  Читать: `docs/CHECKLIST.md`
  Готово, когда: автор подтвердил | Документация: `docs/CHECKLIST.md` (отметить шаги)

## Готово, когда (весь план)
Полный набор тестов и lint зелёные (корневой `CLAUDE.md` «Commands»); миграции применяются на чистой БД; `git diff main` проверен против Hard rules и инвариантов (нет записи в Telegram, нет удаления из MCP, ответы ≤ `page_chars`, новые числа только в `state`); `docker compose up -d --build` поднимает `postgres` + `mcp`; СТОП 6.5 — за автором. Мерж в `main` — автор.

## Отчёт
(после пункта и в конце: подзадачи → коммиты, проверено, упрощено, сомнения)
