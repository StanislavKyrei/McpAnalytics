# P6 — rich-посты Telegram и догрузка пропущенного
Ветка: task/P6-rich-messages

## Цель
Коллектор сохраняет посты нового формата Telegram (rich messages, слой 227+): плоский текст из дерева блоков `msg.rich_message`. Пустое сообщение больше не пропадает молча: оно пишется в лог (warning). Посты, пропущенные до исправления, догружает `ops/refetch.sh DAYS`.

## Контекст
- Корневой `CLAUDE.md` (Hard rules 2, 3, 6, 8, 11, 12; «Cross-cutting invariants»), `app/collector/CLAUDE.md`, `app/cli/CLAUDE.md`, `ops/CLAUDE.md`, `tests/CLAUDE.md`.
- Концепция `docs/spec/concept-v2.md` «Что сохраняется и как помечается».
- `docs/architecture/collector.md` («Message normalization», «Poll loop», «Recheck»), `docs/architecture/deploy.md`.
- Причина: `app/collector/normalize.py` `normalize` берёт текст только из `msg.message`. У rich-поста `message` пустой и `media` = None, поэтому возвращается `None`, но `poll.collect` и `joins.Joiner.history` всё равно сдвигают `last_collected_id` (`advance_collected` по сырому max id). `recheck.recheck` такие посты тоже пропускает.
- Telethon 1.46.0 в dev-контейнере проверен: `LAYER` = 233, у `types.Message` есть поле `rich_message: RichMessage | None`.

## Общие решения
- `RichMessage(blocks, photos, documents, rtl=None, part=None)`. Обход идёт по `rich.to_dict()`: узлы — dict с `'_'` = имя типа.
- RichText → строка:
  - `TextPlain.text`; `TextConcat` — склейка `texts`;
  - `TextUrl` — `text` + ` (url)`, если `url` не входит в текст; `TextEmail`, `TextPhone` — их `text`;
  - `TextImage`, `TextEmpty` → `''`; `TextCustomEmoji` → `alt`; `TextMath` → `source`; `TextDiff` → только `text` (новый);
  - остальные (`Bold`, `Italic`, `Underline`, `Strike`, `Fixed`, `Marked`, `Spoiler`, `Sub/Superscript`, `Anchor`, `Date`, `Mention`, `MentionName`, `Hashtag`, `Cashtag`, `BotCommand`, `BankCard`, `AutoUrl`, `AutoEmail`, `AutoPhone`, `TonAddress`, `Button`) → их `text`;
  - неизвестный тип → общий обход (ниже).
- Блоки: каждый с новой строки, результат проходит `strip()`, длина не ограничивается (rich ≤ 32 768).
  - Одна строка `text`: `PageBlockTitle`, `Subtitle`, `Header`, `Subheader`, `Heading1`…`Heading6`, `Kicker`, `Paragraph`, `Footer`, `Preformatted`, `Thinking`. `AuthorDate` → `author`. `Math` → `source`.
  - `Divider` → пустая строка.
  - `List` (`PageListItemText` / `PageListItemBlocks`) → `• `. `OrderedList` (`PageListOrderedItem*`) → `N. `, где N = `num`, иначе `start` (или 1) + индекс. Вложенные блоки пункта сдвигаются на 2 пробела за уровень; первая строка пункта идёт с маркером.
  - `Table` → `title` отдельной строкой (если не пустой), затем строки: тексты `cells` через ` | `.
  - `Blockquote`, `Pullquote` → `text`, затем `— <caption>`, если caption не пустой. `BlockquoteBlocks` → `blocks` + `— <caption>`.
  - `Photo`, `Video`, `Audio`, `Document`, `Embed`, `Map` → только подпись (`PageCaption.text`, затем `credit`). `Collage`, `Slideshow` → подписи `items`, затем своя.
  - `Details` → `title`, затем `blocks`. `Cover` → вложенный `cover`. `EmbedPost` → `author`, `blocks`, подпись. `RelatedArticles` → `title` и `title` статей. `Channel` → `channel.title`.
  - `Anchor`, `ButtonRow`, `Unsupported` → ничего.
  - Неизвестный тип → общий обход полей `text`, `title`, `caption`, `credit`, `author`, `source`, `alt`, `items`, `blocks`, `rows`, `cells`, `cover` (рекурсивно, строки берутся как есть). Поля `html` и `url` не берутся.
- Без HTML и markdown. Подряд идущие пустые строки схлопываются в одну.
- `normalize`: `rich = getattr(msg, "rich_message", None)`. Текст: `rich_text(rich)`, если он не пустой, иначе `msg.message or ""`. Медиа: при пустом `media_kind(msg.media)` у rich с `photos` будет `"photo"`, с `documents` (без photos) — `"document"`.
- Warning: `Message` (не `MessageService`/`MessageEmpty`), отброшенный как пустой, пишется в лог `log.warning("blank message %s in channel %s dropped; fields: %s", msg.id, <peer channel_id>, ", ".join(names))`. `names` — ключи `msg.to_dict()` с непустыми значениями, кроме `'_'`. Тексты в лог не попадают.
- `app/cli/refetch.py` (`python -m app.cli.refetch DAYS`, `ops/refetch.sh DAYS`), `DAYS` ≥ 1 (argparse). Действует на каналы `status = 'active'`, одна транзакция:
  - новая точка `n` = `max(msg_id)` постов канала с `date < now − DAYS` (вместе с удалёнными); таких нет — `min(msg_id) − 1` постов окна; постов нет совсем — канал не трогается;
  - прямой `UPDATE channels SET last_collected_id = n` только при `n < last_collected_id` (не `advance_collected`);
  - если отмотан хотя бы один канал — `NOTIFY` (`app/common/targets.py` `NOTIFY`).
- Вывод refetch:
  - на канал строка `rewound <name>: <old> -> <new>, read up to <read_until_id>` (`<name>` = `@username` или `#id`, без инвайтов);
  - итог `N channels rewound`, а при N > 0 ещё строка `posts at or below the read mark come back as read`;
  - ошибка → `ERROR: refetch failed (<Class>)`, exit 1.

## Допущения
- Догруженные посты с `msg_id ≤ read_until_id` считаются прочитанными (`read_state_forward_trg`, Hard rule 6 не трогаем). Их видно в `search` / `channel_posts` / `get_posts`, но не в `fetch_new`. Так решил автор.
- Точка отмотки — последний пост до окна, а не `min(msg_id) − 1` окна (решение автора). Так догружаются и каналы, целиком перешедшие на rich.
- Повторный `upsert` уже сохранённых постов обновляет `text` / `media_kind` / `views` / `forwards` без `edited_at`; `dup_of`, `is_ad`, `edited_at`, `deleted_at`, прочитанность и память не меняются (`UPSERT_POST`). Правку старше `recheck_days` так перезапишет без отметки — это принимаем.
- Флаг `RichMessage.part` не разбираем: текст берём как пришёл.
- `media_kind` из `rich.documents` всегда `"document"`, видео внутри rich не различаем (как в запросе).
- Нагрузку догрузки (DAYS × поток каналов, страницами `batch_size`) держит `Tg.call`: паузы и FloodWait.

## Чего не делать
- Никаких новых Telegram-запросов (Hard rule 3), миграций и ключей `state`.
- Не менять форматы выдачи MCP и снапшоты (п. 1.4 только проверяет). Найдена поломка — в отчёт, отдельной задачей.
- Не трогать `read_state` и `advance_collected`. Не хранить HTML, markdown и медиа.
- Не запускать `ops/*.sh` (только `bash -n`).

## Пункт 1. Rich-посты сохраняются
Результат: `collect`, `history` и `recheck` сохраняют rich-посты с плоским текстом, пустое `Message` попадает в лог. | Проверка пункта: `tests/test_normalize.py`, `test_poll.py`, `test_recheck.py`, `test_joins.py`, `test_posts.py`, `test_search.py`, `test_fetch_new.py` зелёные, ruff чистый.
- [x] 1.1 `rich_text`: плоский текст из дерева блоков
  Файлы: `app/collector/normalize.py`, `tests/test_normalize.py` | Что сделать: чистая функция `rich_text(rich) -> str` и помощники по «Общим решениям»; в `normalize` пока не подключать. Тесты на настоящих объектах `telethon.tl.types`:
  - заголовок, параграф, `TextUrl` (url внутри текста и вне), `TextConcat` с `TextBold`;
  - маркированный, нумерованный (`num` и `start`) и вложенный списки;
  - таблица с `title`; фото с подписью и `credit`; коллаж; цитата с caption; `Details`; `Divider`; `Math`;
  - неизвестный тип через общий обход (подменить `'_'` в dict или собрать узел dict-ом); `None` / пустые блоки → `''`.
  Образец: `media_kind` + `tests/test_normalize.py` `test_media_kind` | Рецепт: нет
  Читать: `app/collector/normalize.py`, `tests/test_normalize.py`, «Общие решения» плана
  Готово, когда: тесты файла и ruff зелёные (корневой CLAUDE.md «Commands») | Документация: нет (п. 1.5)
- [x] 1.2 `normalize` берёт rich-текст, пустое пишет в лог
  Файлы: `app/collector/normalize.py`, `tests/test_normalize.py` | Что сделать: подключить `rich_text` и медиа из `photos` / `documents`, добавить warning (см. «Общие решения»). Тесты:
  - `message=''` + `rich_message` → `Post` с ожидаемым текстом;
  - rich только с фото без подписи → `Post(text='', media_kind='photo')`;
  - обычные посты не меняются (существующие тесты зелёные);
  - пустой `Message` → `None` и warning через `caplog`: есть id и имена полей, нет текста;
  - `MessageService` → без warning.
  Образец: `tests/test_normalize.py` `test_skipped`, `test_caption_kept_with_media` | Рецепт: нет
  Читать: `app/collector/normalize.py`, `tests/test_normalize.py`, `tests/fakes.py` `message`
  Готово, когда: `tests/test_normalize.py` и ruff зелёные | Документация: нет (п. 1.5)
- [x] 1.3 Коллектор и recheck на rich-постах
  Файлы: `tests/test_poll.py`, `tests/test_recheck.py`, `tests/test_joins.py`; правка кода — только если тест упал | Что сделать:
  - `run_pass` через `FakeClient` сохраняет rich-пост (`fakes.message(..., rich_message=RichMessage(...))`, текст в `posts.text`) рядом с обычным, `last_collected_id` = max id;
  - история нового канала (`Joiner.history`) сохраняет rich-пост;
  - recheck rich-поста с тем же содержимым не ставит `edited_at`, а при изменённом блоке ставит.
  Можно добавить в `tests/fakes.py` помощник `rich(*blocks, photos=(), documents=())`.
  Образец: `tests/test_poll.py` `test_pass_collects_oldest_first_in_batches`, `tests/test_recheck.py` `test_edits_deletions_and_views`, `tests/test_joins.py` (тест истории нового канала) | Рецепт: нет
  Читать: эти три теста, `tests/fakes.py`, `tests/CLAUDE.md`
  Готово, когда: три файла и ruff зелёные | Документация: `tests/CLAUDE.md`, если добавлен помощник в `fakes.py`
- [x] 1.4 Выдача MCP на длинном rich-тексте (только проверка)
  Файлы: `tests/test_posts.py`, `tests/test_fetch_new.py`, `tests/test_search.py` | Что сделать: пост с текстом от `rich_text` (заголовок первой строкой и ~20 000 символов: абзацы, список, таблица). Проверить:
  - `fetch_new` / `channel_posts` в `full` / `brief` / `headlines` — текст начинается с заголовка, обрезка `cut` с `[cut, N]`, страница ≤ `page_chars`;
  - `get_posts` отдаёт `full`;
  - `search` находит слово из ячейки таблицы и из пункта списка.
  Код и снапшоты не менять; упало — остановиться и описать в отчёте.
  Образец: тесты обрезки и страниц в этих файлах (`grep -n "cut\|page_chars"`) | Рецепт: нет
  Читать: `app/mcp/formatters.py` `cut`, `post_text`; `tests/CLAUDE.md`
  Готово, когда: три файла зелёные | Документация: нет
- [x] 1.5 Документы пункта 1, полный прогон
  Файлы: `app/collector/CLAUDE.md`, `docs/architecture/collector.md`, `docs/spec/concept-v2.md`, `docs/CHECKLIST.md` (только если в нём есть «пустые без медиа») | Что сделать:
  - `CLAUDE.md`: `normalize.py` — `rich_text`, warning о пустом;
  - `collector.md` «Message normalization»: rich-текст по правилам блоков (кратко), медиа из `photos` / `documents`, warning, оговорка про `RichMessage.part`;
  - концепция «Что сохраняется»: «текст, подпись или плоский текст rich-поста»;
  - полный прогон pytest и ruff.
  Образец: нет | Рецепт: нет
  Читать: эти файлы (разделы по `grep -n`)
  Готово, когда: полный pytest и ruff зелёные | Документация: перечисленные файлы

## Пункт 2. Догрузка пропущенных постов
Результат: `ops/refetch.sh DAYS` отматывает `last_collected_id` активных каналов, и следующий проход догружает пропущенное. | Проверка пункта: `tests/test_cli_refetch.py` зелёный, `bash -n ops/refetch.sh`, полный pytest и ruff.
- [ ] 2.1 `app/cli/refetch.py`
  Файлы: `app/cli/refetch.py`, `tests/test_cli_refetch.py` | Что сделать: `rewind(conn, days, now) -> list[...]` (SQL по «Общим решениям»), `run(argv, url, out, now)`, `main` (`DATABASE_URL`, ошибка → только имя класса). Тесты:
  - канал с постами до окна → `max(msg_id)` до окна;
  - только в окне → `min − 1`;
  - без постов, не `active` и с `last_collected_id` уже ниже → не тронут;
  - повторный запуск ничего не меняет;
  - `NOTIFY` только при N > 0; вывод строк;
  - `test_main_prints_class_name_only`.
  Образец: `app/cli/import_channels.py` `run` / `main` + `tests/test_import_channels.py` `test_main_prints_class_name_only` | Рецепт: нет
  Читать: `app/cli/CLAUDE.md`, `app/cli/import_channels.py`, `app/common/targets.py` `NOTIFY`, `tests/test_import_channels.py`, `tests/CLAUDE.md` (фикстуры `db`, `db_commit`)
  Готово, когда: файл теста и ruff зелёные | Документация: нет (п. 2.3)
- [ ] 2.2 Отмотка + проход: сохранность меток и памяти
  Файлы: `tests/test_cli_refetch.py` | Что сделать: сквозной тест.
  - Подготовка: канал `active`, посты 1–5 сохранены, 3 у Telegram — rich (пропущен), `last_collected_id` = 5. У поста 2 `dup_of` и `is_ad`, `read_state.read_until_id` = 4, запись досье и прогноз с `post_id` поста 4.
  - `rewind` → `run_pass` через `FakeClient` (`tests/fakes.py`).
  - Ожидаем: пост 3 добавлен; `dup_of`, `is_ad`, `read_until_id`, досье, прогноз и id постов прежние; `last_collected_id` = 5; пост 3 не входит в непрочитанные (`status`, допущение).
  Образец: `tests/test_poll.py` `test_pass_collects_oldest_first_in_batches`, `tests/test_store.py` `test_upsert_is_idempotent_and_refreshes` | Рецепт: нет
  Читать: `app/collector/store.py` `UPSERT_POST`, `tests/test_poll.py` (заготовки), `tests/test_remember.py` (как вставить запись досье в тесте)
  Готово, когда: файл и ruff зелёные | Документация: нет
- [ ] 2.3 `ops/refetch.sh` и документы
  Файлы: `ops/refetch.sh` (mode 755), `ops/CLAUDE.md`, `app/cli/CLAUDE.md`, `docs/architecture/deploy.md`, `docs/architecture/collector.md`, `docs/CHECKLIST.md` «Открытые шаги» | Что сделать:
  - обёртка: `exec docker compose exec -T mcp python -m app.cli.refetch "$@"`; в шапке — использование, что делает и что прочитанное остаётся прочитанным;
  - строка в таблице `ops/CLAUDE.md`, файл и контракт в `app/cli/CLAUDE.md`, абзац в `deploy.md` / `collector.md`;
  - шаг автора в CHECKLIST: после деплоя P6 `ops/refetch.sh <дней с июля 2026>`, дождаться прохода, проверить `status`.
  Образец: `ops/guide.sh` (ветка без `set`) | Рецепт: нет
  Читать: `ops/CLAUDE.md`, `ops/guide.sh`, `app/cli/CLAUDE.md`
  Готово, когда: `bash -n ops/refetch.sh` (корневой CLAUDE.md «Commands»), `git ls-files -s ops/refetch.sh` = 100755 | Документация: перечисленные файлы
- [ ] 2.4 **СТОП** — деплой и догрузка на сервере (шаг автора)
  Что сделать: автор деплоит ветку после слияния (`ops/deploy.sh`) и запускает `ops/refetch.sh DAYS`. После прохода коллектора проверяет в чате `status` и `search` по rich-посту. Логи `collector` не должны содержать `blank message … dropped` для rich-постов.
  Готово, когда: автор подтвердил. Код до этого шага проверен только на фейках.

## Готово, когда (весь план)
- Полный pytest и ruff зелёные; миграций нет; `bash -n ops/refetch.sh`.
- `git diff main` проверен по Hard rules: нет новых Telegram-запросов, текстов в логах, секретов и HTML.
- Документы обновлены: `app/collector/CLAUDE.md`, `app/cli/CLAUDE.md`, `ops/CLAUDE.md`, `docs/architecture/collector.md`, `deploy.md`, концепция, CHECKLIST.
- Слияние в `main` — за автором.

## Отчёт
(после пункта и в конце: подзадачи → коммиты, проверено, упрощено, сомнения)
