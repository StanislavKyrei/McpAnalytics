# P1 — MVP tg-reader
Ветка: main

## Цель
Сервер на VPS собирает посты ~30 Telegram-каналов в PostgreSQL; MCP-сервер из 11 инструментов отдаёт их и память каналов в чат Claude. Без LLM на сервере. Пункты 1–5 = этапы P1–P5 концепции.

## Контекст
- Корневой `CLAUDE.md` (правила, команды, карта), `tests/CLAUDE.md`, `docs/RECIPES.md`, `docs/CHECKLIST.md`.
- «Концепция» = `docs/spec/concept-v2.md` (649 строк: `grep -n "^##"` и читать раздел диапазоном). `docs/spec/review-v1.md` — только справка.
- Темы `docs/architecture/*.md` создаются подзадачами по списку из `docs/architecture/README.md`.

## Общие решения
- **Версии** (проверены на PyPI/GitHub 24.11.2026, пины точные): Python 3.13 (`python:3.13.18-slim-bookworm`), uv 0.13.9 (`ghcr.io/astral-sh/uv:0.13.9`), `mcp==2.3.0`, `Telethon==1.46.0`, `psycopg[binary]==3.3.9`, `psycopg-pool==3.3.3`, `uvicorn==0.54.0`; dev: `pytest==9.2.0`, `pytest-xdist==3.8.0`, `ruff==0.17.6`. Async-тесты — плагин `anyio` (ставится с `mcp`), без pytest-asyncio. Образы: `postgres:18.7`, `caddy:2.11.9`. Других зависимостей нет.
- **MCP SDK 2.3.0** (сверено с документацией v2.3.0): `from mcp.server.mcpserver import MCPServer`; `MCPServer(name="tg-reader", instructions=INSTRUCTIONS)` (текст — концепция «MCP-сервер» → «Инструкции сервера»); инструменты `@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))` для читающих; ASGI — `mcp.streamable_http_app()` под `uvicorn.run(app, host="0.0.0.0", port=8000, proxy_headers=True, forwarded_allow_ips="*", access_log=False)`; опции `stateless_http=True`, `json_response=True`, `transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)` (Host контролирует Caddy). `/healthz` — `@mcp.custom_route("/healthz", methods=["GET"])`. Тест транспорта — `from mcp import Client; async with Client(mcp) as c`. Пути импорта `ToolAnnotations`, `TransportSecuritySettings` и место опций (конструктор или `streamable_http_app`) — сверить по установленному пакету в `dev`.
- **Модули:** `app/common/` — `config.py` (env), `db.py` (пул, соединение), `migrate.py`, `state.py` (`DEFAULTS`, `get_state`, `set_state`), `targets.py` (разбор @username/t.me/инвайта), `refs.py`, `cursor.py`, `dates.py`. `app/collector/` — `tg.py` (обёртка запросов), `normalize.py`, `store.py`, `poll.py`, `joins.py`, `ads.py`, `dedup.py`, `recheck.py`, `login.py`, `health.py`, `__main__.py`. `app/mcp/` — `server.py`, `__main__.py`, `calllog.py`, `errors.py`, `formatters.py`, `memory_common.py`, `guide.md`, `tools/{diag,status,fetch_new,mark_read,posts,search,channels,memory_read,remember,memory_rewrite,guide}.py`. `app/cli/` — Python-часть `ops/*.sh`, запускается в контейнере `mcp`: `import_channels.py`, `memory.py`, `guide.py`. SQL лежит в модуле, который его выполняет.
- **Compose:** `postgres` (без портов, том `pgdata`, `-c shared_buffers=128MB -c work_mem=8MB -c max_connections=20`, healthcheck `pg_isready`), `mcp` (порт только во внутренней сети, healthcheck `python -c` urllib на `/healthz`), `collector` и `caddy` — профиль `prod`, `dev` — профиль `dev` (target `dev`, `.:/app`, `sleep infinity`). Лимиты памяти: postgres 512m, mcp 256m, collector 256m, caddy 128m. Логи: драйвер `local`, `max-size 10m`, `max-file 5`. Значения env с дефолтами `${VAR:-…}` — локально стек (postgres + mcp + dev) поднимается без `.env`; на сервере `.env` задаёт `COMPOSE_PROFILES=prod` и секреты.
- **Env (`.env.example`, только имена и безопасные примеры):** `COMPOSE_PROFILES`, `POSTGRES_PASSWORD`, `MCP_DOMAIN`, `MCP_PATH_SECRET`, `MCP_TOKEN`, `ALLOWED_IPS` (=`160.79.104.0/21 153.61.208.0/20`, через пробел), `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL`. `DATABASE_URL` собирает compose. Тестовая база: `TEST_ADMIN_URL` в сервисе `dev`.
- **Схема:** `001_init.sql` = SQL концепции «База данных» дословно + триггер `card_history` (BEFORE UPDATE cards) + `INSERT INTO readers VALUES (1,'owner')`. `002_collector.sql`: `channels.joined_at timestamptz`, `channels.old_usernames text[] NOT NULL DEFAULT '{}'`. `003_memory.sql`: уникальные индексы против дублей `dossier` (`COALESCE(channel_id,0), topic_id, post_id, kind` WHERE `post_id IS NOT NULL`) и `forecasts` (`post_id, statement`).
- **Новые ключи `state`** (рецепт 2; добавляются в `DEFAULTS`, список концепции «База данных» и `docs/architecture/database.md` той подзадачей, что вводит): `request_gap_s` 1 · `flood_extra_s` 5 · `flood_retries` 2 · `batch_size` 100 · `pass_stale_min` 60 · `last_recheck_at` · `topic_similar` 0.6 · `entry_max` 400 · `dossier_warn` 36000 · `forecast_min` 5.
- **Константы:** `NOTIFY` канал `channel_changed`; advisory lock: миграции `7301`, коллектор `7302`. Сколько непрочитанного/сутки и т.п. — только из `state`.
- **Ошибки:** `ToolError(code, what, todo)` → `ERROR <code>: <what>. <todo>`, коды — только из концепции «MCP-сервер» → «Общие правила».
- **Журнал:** `calllog.logged(tool_name)` — обёртка каждого инструмента: `tool_calls(tool, args, ms, out_chars, ok)`, из `args` вырезаются ключи `text`, `digest`, `head`, `statement`, `note` (и внутри `items`); `ok = not out.startswith("ERROR")`.
- **Снапшоты:** фикстура `snapshot` в `tests/conftest.py`, файлы `tests/snapshots/<name>.txt`, `UPDATE_SNAPSHOTS=1` перезаписывает.
- **Фейк Telegram:** `tests/fakes.py` — `FakeClient` (сообщения-фикстуры, FloodWait по требованию, журнал вызовов); реальной сети нет.
- Каждая подзадача с тестами вписывает свои тест-файлы в таблицу `tests/CLAUDE.md`.
- Тесты ops-скриптов — `bash -n` в `dev`; `ops/*.sh` Claude не запускает.

## Допущения
- ID `P1`, slug `mvp`. Подзадачи нумеруются `<пункт>.<n>`, коммиты `P1.<пункт>.<n>: …`.
- `guide.md` лежит в `app/mcp/` (в концепции — `mcp/guide.md`, это то же место по карте CLAUDE.md).
- `ping` и `echo(n)` — диагностика пункта 1; `echo` может превышать `page_chars` (нужен для замера 20/40/80 тыс.). `ping` удаляется в 3.10; `echo` — в 1.12, после замера в приёмке 1.11 (решение автора 25.11.2026: приёмка перенесена в пункт 6, а замер 80 тыс. другими инструментами не сделать). До 1.12 инструментов 11 + `echo`, после — ровно 11.
- `collector` и `caddy` — в профиле `prod`: локально они не нужны (нет сессии, нет домена).
- Caddy поддерживает оба способа доступа сразу; `ops/deploy.sh` отказывается работать, если `MCP_PATH_SECRET`, `MCP_TOKEN` или (с 1.9b) `POSTGRES_PASSWORD` короче 32 символов. После приёмки (1.12) остаётся один способ.
- Доработки 1.9a–1.9c — по аудиту кода 1.1–1.9, проверены по коду и документам 25.11.2026. Исходящие адреса Anthropic (platform.claude.com/docs/en/api/ip-addresses, прочитано 25.11.2026): `160.79.104.0/21`, `153.61.208.0/20`, IPv6 нет; список зафиксирован в 1.9a, т.к. у implementer-а нет WebFetch.
- В `docs/CHECKLIST.md` шага приёмки 1.11 ещё не было — 1.9a создаёт его.
- Отброшено при проверке: (1) «lifespan входит заново на каждый stateless-запрос» — в SDK 2.3.0 `StreamableHTTPSessionManager.run()` входит в lifespan один раз и передаёт его состояние каждому запросу; текст `mcp-tools.md` верен; HTTP-тест 1.9c всё равно закрепляет это на будущие обновления SDK. (2) «SDK может отдать клиенту текст исключения» — `mcpserver/tools/base.py`: всё, кроме `ToolError`/`ResourceError`/`MCPError`, уходит как `Error executing tool <name>` без текста; запасная правка `logged` не нужна, остаётся только тест-сторож. (3) «`logged` теряет исходное исключение, если вставка ok=false падает» — исходное остаётся в `__context__`, SDK логирует трассировку с цепочкой, клиент в обоих случаях видит одинаковый общий текст; правка и тест не нужны (простота).
- 1.9c — только тесты и документация, код сервера не меняется. HTTP-тест вызывает `ping`, поэтому в 3.10 (удаление `ping`) добавлен `tests/test_mcp_http.py`.
- `stateless_http=True`, `json_response=True`; если приёмка покажет проблемы — меняется в 1.12.
- Коллектор без `TG_API_ID` или без файла сессии пишет одну строку в лог и ждёт, вход не запрашивает.
- Лимит вступлений — по `channels.joined_at` за скользящие 24 часа; ставится только при реальном вступлении.
- Старый username для ref: коллектор при смене username переносит старый в `channels.old_usernames`.
- «Прогнозы» и «Смена позиций» — виртуальные темы (из `forecasts` и из `dossier.kind='shift'` канала); `remember` с такой темой → `bad_args`.
- Резонанс: медиана просмотров канала за 30 дней считается в запросе, без хранения.
- Проверку восстановления из дампа и подбор `dup_similarity` на реальных данных делает автор на сервере (2.12); Claude к серверу не подключается.
- После пункта 4 отдельного деплоя нет: деплой с памятью — в 5.5.
- 25.11.2026 автор решил: сначала вся система (пункты 1–5 без шагов автора), потом деплой. Шаги автора и зависящие от них подзадачи (1.10–1.12, 2.12–2.13, 3.11, 5.5–5.7) перенесены в пункт 6, номера сохранены. Деплой один — в 1.10, уже со всей системой; в 3.11 и 5.5 деплой повторно не нужен. 5.4 пишет шаг скила в CHECKLIST условно («если приёмка 1.11 покажет, что нужен»). Риск: если 1.11 покажет, что без OAuth нельзя, доступ переделывается после всей системы.

## Чего не делать
- LLM и ключи моделей; поиск по смыслу; веб-админка; публикация в Telegram; рассылка по расписанию; хранение медиа и версий постов; перенос данных старой системы; подключение Claude Code к MCP.
- Инструмент `stats`, страница памяти, restic/S3, OAuth/`fastmcp` (только если приёмка 1.11 покажет, что без него нельзя — тогда отчёт, не код).
- Зависимости сверх «Общих решений» (никаких pytest-asyncio, syrupy, SQLAlchemy, FastAPI, httpx-клиента в коде).
- Правка применённой миграции; `docker compose down -v`; чтение `.env`, `*.session`, `backups/`; запуск `ops/*.sh` и коллектора против Telegram.

## Пункт 1. Сервер и связь
Результат: MCP на VPS за Caddy отвечает чату `ping`/`echo`, вызовы в `tool_calls`; выбран способ доступа и `page_chars`. | Проверка пункта: полный набор тестов и lint зелёные; `docker compose up -d --build` → `mcp` healthy.

- [x] 1.1 Каркас репозитория
  Файлы: `pyproject.toml`, `uv.lock`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `app/__init__.py`, `tests/conftest.py`, `tests/test_conftest.py` | Что сделать: пины из «Общих решений», ruff (py313, line 100) и pytest в `pyproject`; `uv.lock` — `MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD":/app -w /app ghcr.io/astral-sh/uv:0.13.9-python3.13-trixie-slim uv lock`; Dockerfile: стадии `prod` (`uv sync --locked --no-dev`, uid 1000) и `dev`; compose: `postgres` и `dev` (остальные сервисы добавят их подзадачи); conftest: временная база на процесс/xdist-воркер из `TEST_ADMIN_URL`, `DROP … WITH (FORCE)` в конце, фикстуры `db` (откат) и `db_commit` (коммит + очистка), `snapshot`.
  Образец: образца нет | Рецепт: нет
  Читать: корневой `CLAUDE.md`, `tests/CLAUDE.md`, концепция «Доступ, безопасность, развёртывание» → «Docker Compose», «Сервер»
  Готово, когда: `docker compose --profile dev up -d --build dev`; тесты `tests/test_conftest.py` и lint по «Commands» зелёные; `.env.example` без значений секретов | Документация: `tests/CLAUDE.md` «Entry points»

- [x] 1.2 CI
  Файлы: `.github/workflows/ci.yml` | Что сделать: на push — `docker compose --profile dev up -d --build dev`, lint, `pytest -q -n auto`, сборка образа `prod`; без секретов.
  Образец: образца нет | Рецепт: нет
  Читать: корневой `CLAUDE.md` «Commands», концепция «Тесты и план работ» → «Тесты»
  Готово, когда: шаги workflow — дословно команды из «Commands», и они проходят локально; сам workflow проверяется первым push после привязки GitHub (шаг автора в CHECKLIST «0») | Документация: нет

- [x] 1.3 Конфиг, пул, раннер миграций
  Файлы: `app/common/config.py`, `app/common/db.py`, `app/common/migrate.py`, `tests/conftest.py`, `tests/test_migrate.py` | Что сделать: env → frozen dataclass; `AsyncConnectionPool` и `connect()`; раннер: advisory lock 7301, файлы `db/migrations/NNN_*.sql` по порядку, каждый в своей транзакции, запись в `schema_migrations` (создаёт её сам, если нет), `python -m app.common.migrate`, функция `pending(conn, dir)` для коллектора; conftest мигрирует временную базу раннером. Тесты: порядок, повтор без эффекта, сбойная миграция откатывается целиком (миграции из временного каталога).
  Образец: фикстуры `tests/conftest.py` (1.1) | Рецепт: нет
  Читать: концепция «База данных» (абзац перед SQL), `tests/CLAUDE.md`
  Готово, когда: `tests/test_migrate.py` и lint зелёные | Документация: `tests/CLAUDE.md` таблица

- [x] 1.4 Схема `001_init.sql` и `state`
  Файлы: `db/migrations/001_init.sql`, `app/common/state.py`, `tests/test_schema.py`, `docs/architecture/database.md` | Что сделать: SQL концепции дословно + триггер `card_history` + строка `readers`; `state.py`: `DEFAULTS` со всеми ключами концепции, `get_state(conn,key)` (дефолт, если строки нет), `set_state`. Тесты: каждый `CHECK` (dossier: ссылка обязательна для канала, `note` только `_global`, `summary`↔`covers_until`), `cards_channel_uq` для `_global`, триггер пишет историю, `tsv` заполняется, дефолты `state`.
  Образец: `tests/test_migrate.py` (1.3) | Рецепт: 1, 2
  Читать: концепция «База данных», `docs/RECIPES.md` п.1–2
  Готово, когда: полный набор тестов и lint зелёные; миграции на чистой базе (временная база тестов) | Документация: `docs/architecture/database.md` (создать из концепции)

- [x] 1.5 Сервер MCP
  Файлы: `app/mcp/server.py`, `app/mcp/__main__.py`, `docker-compose.yml`, `tests/test_mcp_server.py` | Что сделать: `MCPServer` с `instructions` из концепции и опциями из «Общих решений»; пул в lifespan (если `MCPServer(lifespan=…)` есть в 2.3.0) или ленивое открытие; `/healthz` = `SELECT 1` → 200/503; `python -m app.mcp`: миграции, затем uvicorn; сервис `mcp` в compose. Тесты: текст `instructions`, `/healthz` через ASGI (Starlette `TestClient`).
  Образец: образца нет (документация SDK v2.3.0 через `uv run python -c "help(...)"` в `dev`) | Рецепт: нет
  Читать: концепция «MCP-сервер» (до «Инструменты»), «Docker Compose»; «Общие решения» → MCP SDK
  Готово, когда: `tests/test_mcp_server.py` и lint зелёные; `docker compose up -d --build` → `docker compose ps` показывает `mcp` healthy | Документация: `docs/architecture/mcp-tools.md` (создать: транспорт, опции, healthz)

- [x] 1.6 Журнал вызовов, `ping` и `echo`
  Файлы: `app/mcp/calllog.py`, `app/mcp/tools/diag.py`, `app/mcp/server.py`, `tests/test_mcp_diag.py` | Что сделать: обёртка `logged` по «Общим решениям»; `ping` → `pong <время Тбилиси>`; `echo(n)` → ровно n символов кириллицы (1 ≤ n ≤ 200 000, иначе `ERROR bad_args`); оба `read_only_hint`. Тесты через `Client(mcp)`: список инструментов и аннотации, длина `echo`, строка в `tool_calls` (args без текстов), `ok=false` для ошибки.
  Образец: `tests/test_mcp_server.py` (1.5) | Рецепт: 3 (кроме `guide.md` и таблицы концепции — диагностика временная)
  Читать: концепция «MCP-сервер» → «Общие правила», `docs/RECIPES.md` п.3
  Готово, когда: `tests/test_mcp_diag.py` и lint зелёные | Документация: `docs/architecture/mcp-tools.md`

- [x] 1.7 Caddy
  Файлы: `Caddyfile`, `docker-compose.yml`, `docs/architecture/deploy.md` | Что сделать: сайт `{$MCP_DOMAIN}`; не из `{$ALLOWED_IPS}` → 404; `/{$MCP_PATH_SECRET}/mcp` → прокси на `mcp:8000/mcp`; `/mcp` с `Authorization: Bearer {$MCP_TOKEN}` → прокси; остальное 404; лог с фильтром: удалить `request>uri` и `request>headers>Authorization`; сервис `caddy` (профиль `prod`, 80/443, том `caddydata`).
  Образец: образца нет | Рецепт: нет
  Читать: концепция «Доступ к MCP», «Угрозы и что их закрывает», «Docker Compose»
  Готово, когда: `MSYS_NO_PATHCONV=1 docker run --rm -e MCP_DOMAIN=localhost -e MCP_PATH_SECRET=<32 x> -e MCP_TOKEN=<32 y> -e ALLOWED_IPS=127.0.0.1/32 -v "$PWD/Caddyfile":/etc/caddy/Caddyfile caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile` проходит | Документация: `docs/architecture/deploy.md` (создать: доступ, сервисы, профили, env)

- [x] 1.8 Подготовка VPS
  Файлы: `ops/server-setup.sh`, `docs/CHECKLIST.md` | Что сделать: идемпотентный скрипт для Ubuntu LTS под root: пользователь `deploy` (uid 1000) с ключом root, `PasswordAuthentication no`, `PermitRootLogin no`, ufw (deny incoming; OpenSSH, 80, 443), swap 2 ГБ, Docker + compose plugin, `/srv/tg-reader` владельцу `deploy`; в CHECKLIST раздел «Пункт 1» — точные шаги автора (A-запись, первый вход, запуск скрипта, клон репозитория, `.env` из `.env.example` с `openssl rand -hex 24` для секретов).
  Образец: образца нет | Рецепт: нет
  Читать: концепция «Сервер (1 vCPU, 2 ГБ RAM, 30 ГБ)», `docs/CHECKLIST.md`
  Готово, когда: `docker compose exec -T dev bash -n ops/server-setup.sh` без ошибок | Документация: `docs/architecture/deploy.md` (сервер)

- [x] 1.9 Деплой и смена секрета
  Файлы: `ops/deploy.sh`, `ops/rotate-secret.sh`, `docs/architecture/deploy.md` | Что сделать: `deploy.sh` — проверка длины секретов в `.env` (≥ 32, без вывода значений), дамп базы в `backups/` (если postgres запущен), `git pull --ff-only`, `docker compose up -d --build`, ожидание healthy; `down` нигде, `-v` нигде. `rotate-secret.sh path|token` — новое значение в `.env` (sed), `docker compose up -d caddy`, печать нового адреса/заголовка один раз и шаги в claude.ai.
  Образец: `ops/server-setup.sh` (1.8) | Рецепт: нет
  Читать: концепция «Деплой», «Доступ к MCP» (смена секрета)
  Готово, когда: `bash -n` обоих скриптов в `dev` | Документация: `docs/architecture/deploy.md`

- [x] 1.9a Доступ: диапазоны IP Anthropic и диагностика отказов
  Файлы: `docker-compose.yml`, `.env.example`, `docs/architecture/deploy.md`, `docs/spec/concept-v2.md`, `docs/CHECKLIST.md` | Что сделать: `ALLOWED_IPS` = `160.79.104.0/21 153.61.208.0/20` (исходящие адреса Anthropic, platform.claude.com/docs/en/api/ip-addresses, проверено 25.11.2026; IPv6 нет) — дефолт в compose, `.env.example`, таблица Env в `deploy.md`, концепция: таблица «Решения» → Доступ, «Доступ к MCP» п.1, «Проверить в P1», в «Источники» добавить ссылку на страницу адресов. CHECKLIST «Пункт 1»: после «Проверка снаружи» новый шаг «Приёмка в claude.ai (1.11)»: (а) отказы — `docker compose logs --no-log-prefix --since 1h caddy | grep '"status":404' | grep -o '"remote_ip":"[^"]*"' | sort | uniq -c` (лог Caddy — JSON, путь и `Authorization` удалены, команда выводит только IP); IP вида `172.x`/`10.x` = Docker подменил адрес → сообщить Claude; (б) коннектор не подключается, а в логе 404 с IP вне списка: временно `ALLOWED_IPS=0.0.0.0/0` в `.env` (секрет всё равно защищает), `docker compose up -d caddy`, `ping` из чата, IP из лога, вернуть фильтр с нужным диапазоном и снова `up -d caddy` (бывало, что коннекторы ходили не с опубликованных адресов); (в) «Request headers» — бета, видна не всем; значение `Bearer <token>` (слово, пробел, токен); раздела нет → секрет в пути; (г) `instructions` просят `guide()`, его нет до 5.3: ошибка неизвестного инструмента ожидаема и не провал пункта «чат следует instructions».
  Образец: образца нет | Рецепт: нет
  Читать: `docs/architecture/deploy.md`, `docs/CHECKLIST.md` «Пункт 1», концепция «Доступ к MCP», «Что ещё открыто» → «Проверить в P1», таблица «Решения»
  Готово, когда: `caddy validate` (команда `docs/architecture/deploy.md` «Checking the Caddyfile») проходит с `-e ALLOWED_IPS="160.79.104.0/21 153.61.208.0/20"`; `grep -rn "160.79.104.0/21" --exclude-dir=.git .` — везде рядом второй диапазон (кроме `docs/tasks/`) | Документация: `docs/architecture/deploy.md` (Env, команда проверки с двумя CIDR)

- [x] 1.9b `deploy.sh`: пароль Postgres
  Файлы: `ops/deploy.sh`, `docs/architecture/deploy.md` | Что сделать: `SECRETS="POSTGRES_PASSWORD MCP_PATH_SECRET MCP_TOKEN"` — та же проверка длины ≥ 32 и `unset`; комментарий: пустой пароль → compose молча берёт `local-only`; значения не печатать, текст ошибки прежний (с именем переменной). `deploy.md`: в «Access» строка про отказ `deploy.sh` — три имени; в таблице Env у `POSTGRES_PASSWORD`: применяется только при первой инициализации тома `pgdata`; сменить позже — `docker compose exec postgres psql -U tgreader -d tgreader`, там `\password tgreader` (= ALTER USER, пароль не попадает в историю shell) плюс правка `.env` и `docker compose up -d`, одной правки `.env` мало.
  Образец: цикл проверки секретов в `ops/deploy.sh` (1.9) | Рецепт: нет
  Читать: `ops/deploy.sh`, `docs/architecture/deploy.md`
  Готово, когда: `docker compose exec -T dev bash -n ops/deploy.sh` без ошибок; `deploy.md` обновлён | Документация: `docs/architecture/deploy.md`

- [x] 1.9c MCP по настоящему HTTP
  Файлы: `tests/test_mcp_http.py`, `tests/test_mcp_diag.py`, `tests/CLAUDE.md`, `docs/architecture/mcp-tools.md` | Что сделать (только тесты, код сервера не меняется): `test_mcp_http.py` — `with TestClient(build_app(), follow_redirects=False)` при `DATABASE_URL` = `db_commit` (как `tests/test_mcp_server.py`); POST `/mcp` с `Accept: application/json, text/event-stream`, `Content-Type: application/json`: `initialize` (версия — константа протокола установленного SDK, `grep -rn PROTOCOL_VERSION` в пакете `mcp` в `dev`) → `tools/list` → `tools/call ping` с заголовком `MCP-Protocol-Version` из ответа `initialize`; каждый ответ 200, `application/json`, не редирект. Пул: 3 вызова подряд и 5 параллельных `ping` (`ThreadPoolExecutor` на одном `TestClient`) успешны, `server._pool` — тот же объект до и после, строк `tool_calls` ровно по числу `tools/call`. GET и DELETE `/mcp` → код < 500. В `test_mcp_diag.py` — сторож текста исключения: отдельный `MCPServer(name="t", lifespan=server.lifespan)` внутри теста (не глобальный `mcp`), инструмент `logged("boom")` бросает `ValueError("secret detail")`, через `Client` → `is_error`, в тексте нет `secret detail`, в `tool_calls` строка `ok=false`.
  Образец: `tests/test_mcp_server.py::test_healthz_ok`, `tests/test_mcp_diag.py::test_ping` | Рецепт: нет
  Читать: `tests/CLAUDE.md`, `docs/architecture/mcp-tools.md`, `app/mcp/server.py`, `app/mcp/calllog.py`
  Готово, когда: полный набор тестов и lint по «Commands» зелёные | Документация: `tests/CLAUDE.md` — строка таблицы «`app/mcp/server.py` HTTP-транспорт» → `tests/test_mcp_http.py`, в «Fake samples» строка про HTTP-тест; `mcp-tools.md` — где тестируется транспорт (HTTP и in-memory), что SDK прячет текст исключения (закреплено тестом)

## Пункт 2. Коллектор
Результат: коллектор на сервере собирает ~30 каналов раз в 20 минут, вступает по лимитам, помечает рекламу и дубли, перепроверяет; ночной бэкап. | Проверка пункта: полный набор тестов и lint зелёные.

- [x] 2.1 Обёртка запросов Telethon и фейк
  Файлы: `app/collector/tg.py`, `tests/fakes.py`, `tests/test_tg.py`, `app/common/state.py`, `docs/architecture/collector.md` | Что сделать: один `call(request)` для всех запросов: пауза ≥ `request_gap_s` между стартами, `flood_sleep_threshold=0`, FloodWait ≤ `flood_wait_max_s` → сон + `flood_extra_s`, не больше `flood_retries`; длиннее → `state.flood_until` и исключение `FloodStop`; разрешённые запросы — белый список (чтение + 4 записи из Hard rule 3). `FakeClient` по «Общим решениям». Тесты: паузы, ретраи, `flood_until`; тест-сторож: все имена `*Request` в `app/collector/` входят в белый список.
  Образец: образца нет | Рецепт: 6, 2 (ключи `request_gap_s`, `flood_extra_s`, `flood_retries`, `batch_size`)
  Читать: концепция «Коллектор» (начало и «Цикл опроса», последний абзац; «Записи в Telegram»), `docs/RECIPES.md` п.2, 6
  Готово, когда: `tests/test_tg.py` и lint зелёные | Документация: `docs/architecture/collector.md` (создать), `tests/CLAUDE.md` «Fake samples», `database.md` (ключи state)

- [x] 2.2 Нормализация сообщения и вход
  Файлы: `app/collector/normalize.py`, `app/collector/login.py`, `ops/login.sh`, `tests/test_normalize.py` | Что сделать: Telethon `Message` → dataclass с полями концепции «Что сохраняется» (`media_kind` из 8 значений, форвард, `grouped_id`, UTC); служебные и пустые без медиа → `None`. `login.py`: интерактивный вход в файл сессии `/session/tg.session` (права 600), без вывода секретов; `ops/login.sh` = `docker compose run --rm collector python -m app.collector.login`.
  Образец: `tests/test_tg.py` (2.1) | Рецепт: 6
  Читать: концепция «Запуск и старая система», «Что сохраняется и как помечается»
  Готово, когда: `tests/test_normalize.py` и lint зелёные (объекты `telethon.tl.types` строятся офлайн); `bash -n ops/login.sh` | Документация: `docs/architecture/collector.md`

- [x] 2.3 Миграция 002 и запись постов
  Файлы: `db/migrations/002_collector.sql`, `app/collector/store.py`, `tests/test_store.py`, `docs/architecture/database.md` | Что сделать: колонки 002 из «Общих решений»; `upsert_posts` по (`channel_id`,`msg_id`) (при повторе обновляет текст/просмотры, не трогает `dup_of`, `is_ad` пересчитывается позже в 2.8), `advance_collected(channel, id)` только вперёд, `set_channel_error`, `update_username` (старый → `old_usernames`), `write_last_pass`.
  Образец: `tests/test_schema.py` (1.4) | Рецепт: 1
  Читать: концепция «Цикл опроса», «Что сохраняется…», «База данных»
  Готово, когда: полный набор тестов и lint зелёные (upsert идемпотентен, альбом из двух проходов хранится целиком) | Документация: `database.md`

- [x] 2.4 Цикл опроса
  Файлы: `app/collector/poll.py`, `app/collector/__main__.py`, `tests/test_poll.py`, `docs/architecture/collector.md` | Что сделать: `python -m app.collector`: нет `TG_API_ID`/сессии → лог и ожидание; advisory lock 7302; ждать, пока `migrate.pending()` пуст; `LISTEN channel_changed`; проход раз в `poll_minutes` или по NOTIFY: `flood_until` → пропуск; `new` → `joins.process` (заглушка-хук до 2.6); `active` → сообщения с id > `last_collected_id` пачками `batch_size` от старых к новым, upsert, сдвиг; сбой канала → `error` на строке, проход идёт дальше; итог в `last_pass`; пинг `HEALTHCHECK_URL` (функция внедряется, в тестах фейк).
  Образец: `tests/test_store.py` (2.3), `tests/fakes.py` | Рецепт: 6
  Читать: концепция «Цикл опроса», «Состояния канала», `tests/CLAUDE.md` «Traps»
  Готово, когда: `tests/test_poll.py` (возобновление после сбоя, один канал падает — остальные собраны, `flood_until`, NOTIFY будит) и lint зелёные | Документация: `collector.md`

- [x] 2.5 Сервис коллектора в compose
  Файлы: `docker-compose.yml`, `app/collector/health.py`, `tests/test_collector_health.py` | Что сделать: сервис `collector` (профиль `prod`, том `tgsession:/session` только здесь, `depends_on` postgres и mcp healthy), healthcheck `python -m app.collector.health` = возраст `last_pass` < `pass_stale_min`.
  Образец: `tests/test_poll.py` (2.4) | Рецепт: 2 (`pass_stale_min`)
  Читать: концепция «Docker Compose», «Угрозы…» (сессия)
  Готово, когда: тест health и lint зелёные; `docker compose config` без ошибок | Документация: `deploy.md`

- [x] 2.6 Новые каналы: вступление, история, архив
  Файлы: `app/collector/joins.py`, `app/collector/poll.py`, `tests/test_joins.py` | Что сделать: `new` → `joining`: определить по username (`ResolveUsername`) или инвайту (`CheckChatInvite`, при необходимости `ImportChatInvite`), сохранить `tg_id`/`access_hash`; уже участник → без вступления; иначе `JoinChannel` с лимитом 1 за проход и `join_per_day` за 24 ч (`joined_at`); история `history_days` от новых к старым пачками; `read_state` всех читателей = последний id; `active`. Ошибки → 5 фиксированных текстов концепции, статус `error`. `archived` → `LeaveChannel`. Тест: хэш инвайта не попадает в `error`, логи (`caplog`) и исключения.
  Образец: `tests/test_poll.py` (2.4) | Рецепт: 5 (переходы), 6
  Читать: концепция «Новый канал», «Состояния канала», «Записи в Telegram»
  Готово, когда: `tests/test_joins.py` и lint зелёные | Документация: `collector.md`

- [x] 2.7 Импорт списка каналов
  Файлы: `app/common/targets.py`, `app/cli/import_channels.py`, `ops/import-channels.sh`, `tests/test_import_channels.py` | Что сделать: разбор цели (`@x`, `x`, `t.me/x`, `https://t.me/+hash`, `t.me/joinchat/hash`); CSV `target,groups,side` из stdin → `channels` (`new`) + `channel_groups`, повтор без дублей, `NOTIFY`; вывод без инвайтов. `ops/import-channels.sh channels.csv` = `docker compose exec -T mcp python -m app.cli.import_channels < "$1"`.
  Образец: `tests/test_store.py` (2.3) | Рецепт: 1 (секрет `invite` не печатается — тест)
  Читать: концепция «Запуск и старая система», `ops/channels.example.csv`
  Готово, когда: `tests/test_import_channels.py` и lint зелёные; `bash -n` | Документация: корневой `CLAUDE.md` «Map» (добавить `app/cli/`), `collector.md`

- [x] 2.8 Реклама и дубли
  Файлы: `app/collector/ads.py`, `app/collector/dedup.py`, `app/collector/store.py`, `tests/test_ads_dedup.py` | Что сделать: регулярка концепции → `is_ad`; `dup_of`: форвард из канала в базе (по `fwd_from_*`), перепечатка — нормализованный текст ≥ 200, другой канал, окно `dup_window_days`, `similarity ≥ dup_similarity` (pg_trgm), оригинал — самый ранний. Вызывается после upsert новых постов.
  Образец: `tests/test_store.py` (2.3) | Рецепт: нет
  Читать: концепция «Что сохраняется и как помечается», «Тесты» (пункт «Коллектор»)
  Готово, когда: тесты («рынок рекламы упал» — не реклама; форвард и перепечатка получают `dup_of`; короткий текст — нет) и lint зелёные | Документация: `collector.md`

- [x] 2.9 Перепроверка
  Файлы: `app/collector/recheck.py`, `app/collector/poll.py`, `tests/test_recheck.py` | Что сделать: раз в `recheck_hours` (по `state.last_recheck_at`) посты за `recheck_days` по id пачками: новый текст → перезапись, `edited_at`, пересчёт `is_ad`; нет поста → `deleted_at` (текст остаётся); `views`, `forwards`, `views_updated_at`.
  Образец: `tests/test_poll.py` (2.4) | Рецепт: 2 (`last_recheck_at`), 6
  Читать: концепция «Цикл опроса» п.4
  Готово, когда: `tests/test_recheck.py` и lint зелёные | Документация: `collector.md`

- [x] 2.10 Бэкап и восстановление
  Файлы: `ops/backup.sh`, `ops/pull-backup.sh`, `ops/restore.sh`, `docs/architecture/deploy.md` | Что сделать: `backup.sh` (cron хоста): `pg_dump -Fc` в `/srv/tg-reader/backups`, хранить 7; `pull-backup.sh` (WSL на ПК): скачать свежий дамп по SSH, затем `state.backup_pulled_at = now()`; `restore.sh <dump> [db]`: подтверждение, остановка `collector`/`mcp`, `pg_restore --clean` в указанную базу (по умолчанию — проверочная `tg_restore_check`), запуск обратно.
  Образец: `ops/deploy.sh` (1.9) | Рецепт: 2 (`backup_pulled_at` пишет только ops)
  Читать: концепция «Бэкап»
  Готово, когда: `bash -n` всех трёх в `dev` | Документация: `deploy.md`

- [x] 2.11 Чек-лист запуска коллектора
  Файлы: `docs/CHECKLIST.md` | Что сделать: раздел «Пункт 2» — точный порядок: остановить старую систему → завершить её сессию → `TG_API_ID`/`TG_API_HASH` в `.env` → `ops/deploy.sh` → `ops/login.sh` → `ops/import-channels.sh channels.csv` → проверка `last_pass` (psql-команда) → cron для `backup.sh` (строка crontab) → `pull-backup.sh` с ПК → `restore.sh <dump>` в проверочную базу и `select count(*) from posts` → через сутки SQL-запрос пар-кандидатов (`similarity` 0,6–0,9) для подбора `dup_similarity` и команда смены значения.
  Образец: раздел «Пункт 1» в `docs/CHECKLIST.md` (1.8) | Рецепт: нет
  Читать: концепция «Запуск и старая система», «Бэкап»; `ops/*.sh` пункта 2
  Готово, когда: каждый шаг — команда или точное место в интерфейсе | Документация: нет

## Пункт 3. Инструменты чтения
Результат: в чате работают `status`, `fetch_new`, `mark_read`, `get_posts`, `channel_posts`, `search`, `channels`; первый обзор без памяти. | Проверка пункта: полный набор тестов и lint зелёные, снапшоты форматов на месте.

- [x] 3.1 ref, курсор, даты, канал на входе
  Файлы: `app/common/refs.py`, `app/common/cursor.py`, `app/common/dates.py`, `tests/test_refs.py` | Что сделать: ref `name/45` и `c/<tg_id>/45` ↔ (канал, `msg_id`), старый username из `old_usernames`; `resolve_channel(conn, s)` для `@x`, `x`, `t.me/x`, внутреннего id, `_global`; поиск ref-ов в тексте (для «lost refs»); курсор = base64 JSON {канал: msg_id}, ошибка → `bad_cursor`; даты Тбилиси `2026-11-24` / `2026-11-24 14:05` ↔ UTC, короткий вид `11-24 14:05`.
  Образец: `tests/test_import_channels.py` (2.7) | Рецепт: 4 (ref и cursor — контракт)
  Читать: концепция «MCP-сервер» → «Общие правила», «`fetch_new`» (курсор)
  Готово, когда: `tests/test_refs.py` и lint зелёные | Документация: `docs/architecture/mcp-tools.md` (ref, cursor, даты)

- [x] 3.2 Ошибки, форматтеры, страницы
  Файлы: `app/mcp/errors.py`, `app/mcp/formatters.py`, `tests/test_formatters.py` | Что сделать: `ToolError` и коды; строка поста (`[ref] MM-DD HH:MM · views 12k x1.8 · photo`), обрезка до `mode_chars[mode]` по границе предложения с `[cut, N]`, заголовок страницы (`page · posts · chars · left · cursor`), сборщик страницы под `page_chars`; `OK: …` для записей.
  Образец: `tests/test_refs.py` (3.1) | Рецепт: 4
  Читать: концепция «`fetch_new`» (пример), «Общие правила»
  Готово, когда: `tests/test_formatters.py` (снапшоты) и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.3 `status`
  Файлы: `app/mcp/tools/status.py`, `app/mcp/server.py`, `tests/test_status.py` | Что сделать: все строки примера концепции: время, последний проход, flood, дни с `backup_pulled_at` (> 7 — напоминание), непрочитано по группам/каналам (без рекламы, удалённых, дублей), ошибки каналов, сбор простаивает > `pass_stale_min`, просроченные прогнозы, темы > `topic_soft`, размер досье канала vs `dossier_channel_max`. Пустые таблицы — строки с нулями.
  Образец: `app/mcp/tools/diag.py::echo` + `tests/test_mcp_diag.py` (1.6) | Рецепт: 3
  Читать: концепция «`status`», «Общие правила», `docs/RECIPES.md` п.3
  Готово, когда: снапшот и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.4 `fetch_new`: выборка и страницы
  Файлы: `app/mcp/tools/fetch_new.py`, `app/mcp/server.py`, `tests/test_fetch_new.py` | Что сделать: `group`/`channels`/`mode`/`cursor`; непрочитанное `msg_id > max(read_until_id, cursor[канал])`, без рекламы и удалённого; порядок каналов по числу непрочитанного, внутри по времени; ≤ `page_per_channel` на канал, ≤ `page_chars`; `left` точен; курсор накапливается и покрывает скрытые дубли и рекламу.
  Образец: `app/mcp/tools/status.py` + `tests/test_status.py` (3.3) | Рецепт: 3
  Читать: концепция «`fetch_new`», «Тесты» (Курсор, Страницы)
  Готово, когда: тесты (каждый пост ровно один раз за все страницы, квота, бюджет, `left`) и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.5 `fetch_new`: альбомы, дубли, шапки, резонанс
  Файлы: `app/mcp/tools/fetch_new.py`, `tests/test_fetch_new.py` | Что сделать: альбом по `grouped_id` склеен, ref — минимальный `msg_id`; дубль: оригинал в выборке → один пост + `also:`; оригинал прочитан → `repost of … (already read)` + текст канала, если есть; перед постами канала — строка канала (группы, side, `card vN`) и шапка карточки; `xN.N` = просмотры / медиана канала за 30 дней, `~` для постов моложе суток. Снапшот на фикстуре.
  Образец: тесты 3.4 | Рецепт: 3, 4
  Читать: концепция «`fetch_new`»
  Готово, когда: `tests/test_fetch_new.py` и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.6 `mark_read`
  Файлы: `app/mcp/tools/mark_read.py`, `app/mcp/server.py`, `tests/test_mark_read.py` | Что сделать: по `cursor` или `before_date` (+`group`), `read_until_id` только вперёд, `digest` → `digests` (`scope`, `posts_count`), повтор безопасен; ответ `OK: N channels advanced, M posts marked read, digest #K saved`; `digest` не в `tool_calls.args`.
  Образец: тесты 3.4 | Рецепт: 3
  Читать: концепция «`mark_read`», «Тесты» (Курсор и отметка)
  Готово, когда: тесты (пост между `fetch_new` и `mark_read` не теряется; назад не двигается) и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.7 `get_posts` и `channel_posts`
  Файлы: `app/mcp/tools/posts.py`, `app/mcp/server.py`, `tests/test_posts.py` | Что сделать: `get_posts(refs 1–20)` — полный текст, дата, просмотры/пересылки, `edited`/`deleted`, оригинал форварда, кто ещё переслал; ошибки `unknown_ref`, `bad_args`. `channel_posts(channel, since, until, mode=brief, cursor)` — хронологически, независимо от отметки, страницами.
  Образец: `app/mcp/tools/fetch_new.py` (3.4–3.5) | Рецепт: 3
  Читать: концепция «`get_posts`, `channel_posts`, `search`»
  Готово, когда: снапшоты и тесты ошибок, lint зелёные | Документация: `mcp-tools.md`

- [x] 3.8 `search`
  Файлы: `app/mcp/tools/search.py`, `app/mcp/server.py`, `tests/test_search.py` | Что сделать: `websearch_to_tsquery` по `russian` и `english`, ранжирование с учётом свежести, < 3 результатов → добавить trigram; фильтры `channels`, `group`, `since`, `until`, `limit`, `offset`; сниппет `ts_headline`; реклама исключена.
  Образец: `app/mcp/tools/posts.py` (3.7) | Рецепт: 3
  Читать: концепция «`get_posts`, `channel_posts`, `search`»
  Готово, когда: тесты (фраза, минус, OR, нечёткий добор, без рекламы) и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.9 `channels`
  Файлы: `app/mcp/tools/channels.py`, `app/mcp/server.py`, `tests/test_channels_tool.py` | Что сделать: `list` (поля концепции, без `invite`), `add` (через `targets.py`, `new` + `NOTIFY`, место в очереди и остаток лимита вступлений за 24 ч), `pause`/`resume` (из `error` и `paused` → `new`/`active` по концепции)/`archive`/`set_groups`/`set_side`; удаления нет.
  Образец: `app/mcp/tools/mark_read.py` (3.6) | Рецепт: 3, 5 (переходы статусов), 1 (секрет не в выводе — тест)
  Читать: концепция «`channels`», «Состояния канала»
  Готово, когда: тесты (инвайт не в выводе, NOTIFY через `db_commit`) и lint зелёные | Документация: `mcp-tools.md`

- [x] 3.10 Уборка диагностики и сквозные тесты
  Файлы: `app/mcp/tools/diag.py` (только `echo`), `app/mcp/server.py`, `tests/test_mcp_diag.py` (→ `tests/test_mcp_transport.py`), `tests/test_mcp_http.py` (`ping` → вызов `status`), `docs/architecture/mcp-tools.md`, `docs/CHECKLIST.md`, `ops/rotate-secret.sh`, `docs/architecture/deploy.md`, `tests/CLAUDE.md` | Что сделать: убрать `ping` (ссылки на него в документах и скриптах → `status`); `echo` остаётся до 1.12 (`diag.py` содержит только его); транспортный тест: `Client(mcp)` видит ровно ожидаемый набор инструментов (сейчас 7 + `echo`), у читающих `read_only_hint`, у `mark_read`/`channels` их текущие аннотации, каждый вызов пишет `tool_calls`.
  Образец: `tests/test_mcp_diag.py` (1.6) | Рецепт: 3 (число инструментов)
  Читать: `docs/RECIPES.md` п.3
  Готово, когда: полный набор тестов и lint зелёные | Документация: `mcp-tools.md`, корневой `CLAUDE.md` Map при необходимости

## Пункт 4. Память
Результат: `memory_read`, `remember`, `memory_rewrite`, прогнозы со счётом, `ops/memory.sh`. | Проверка пункта: полный набор тестов и lint зелёные; снапшоты памяти на месте.

- [x] 4.1 Миграция 003 и общее памяти
  Файлы: `db/migrations/003_memory.sql`, `app/mcp/memory_common.py`, `tests/test_memory_common.py`, `docs/architecture/memory.md` | Что сделать: индексы 003; `norm_topic` (lower, ё→е, без пунктуации); размеры темы (действующая сводка + записи после `covers_until` + все `shift`) и досье канала; счёт прогнозов «сбылось N из M» (+«мало данных» при M < `forecast_min`); виртуальные темы.
  Образец: `tests/test_schema.py` (1.4) | Рецепт: 1, 7, 2 (`forecast_min`)
  Читать: концепция «Память», «База данных» (память)
  Готово, когда: полный набор тестов и lint зелёные | Документация: `docs/architecture/memory.md` (создать)

- [x] 4.2 `memory_read`: карточка, оглавление, обзоры
  Файлы: `app/mcp/tools/memory_read.py`, `app/mcp/server.py`, `tests/test_memory_read.py` | Что сделать: `channels` (1–30, `_global`), `card` = `full`/`head`/`none` с `version`, `index` (тема, размер, записей, дата последней, `needs_compaction`), `digests` = N последних; бюджет `page_chars`.
  Образец: `app/mcp/tools/status.py` (3.3) | Рецепт: 3
  Читать: концепция «`memory_read`», «Память» (таблица и шаблон карточки)
  Готово, когда: снапшот и lint зелёные | Документация: `mcp-tools.md`, `memory.md`

- [x] 4.3 `memory_read`: темы и прогнозы
  Файлы: `app/mcp/tools/memory_read.py`, `tests/test_memory_read.py` | Что сделать: `topics` — формат концепции (сводка + записи после неё, `shift` всегда, отозванные сводки не читаются); «Прогнозы» из `forecasts`, «Смена позиций» из `shift`; `forecasts` = `none`/`open`/`all` со счётом.
  Образец: 4.2 | Рецепт: 3
  Читать: концепция «`memory_read`», «Сжатие»
  Готово, когда: снапшот (сводка скрывает старые записи, но не `shift`) и lint зелёные | Документация: `memory.md`

- [x] 4.4 `remember`: entry, shift, note
  Файлы: `app/mcp/tools/remember.py`, `app/mcp/server.py`, `tests/test_remember.py` | Что сделать: пакет 1–50, строка ответа на запись, ошибка одной не отменяет остальные; `ref` существует и принадлежит каналу (`unknown_ref`, `ref_wrong_channel`), `text` ≤ `entry_max`; новая тема похожа (trigram ≥ `topic_similar`) → `similar_topic` с кандидатами, если не `new_topic`; тема > `topic_max` → `topic_full`; повтор без дубля; дата = дата поста; `note` только `_global`; предупреждения `needs_compaction`, `dossier_near_limit` (`dossier_warn`); тексты не в `tool_calls`.
  Образец: `app/mcp/tools/mark_read.py` (3.6) | Рецепт: 3, 7, 2 (`topic_similar`, `entry_max`, `dossier_warn`)
  Читать: концепция «`remember`», «Что писать»
  Готово, когда: тесты каждого кода ошибки и lint зелёные | Документация: `mcp-tools.md`, `memory.md`

- [x] 4.5 `remember`: forecast, outcome и счёт в шапках
  Файлы: `app/mcp/tools/remember.py`, `app/mcp/tools/fetch_new.py`, `app/mcp/tools/status.py`, `tests/test_remember.py`, `tests/snapshots/*` | Что сделать: `forecast` (statement ≤ 400, `deadline`, `deadline_estimated`, ref канала, без дубля); `outcome` закрывает только открытый прогноз; строка канала в `fetch_new` и шапка в `memory_read`: `Open forecasts: N (MM-DD) · hit N of M` (+ «мало данных»); `status` — просроченные.
  Образец: 4.4 | Рецепт: 3, 4, 7
  Читать: концепция «`remember`», «Что писать» п.4–5
  Готово, когда: снапшоты обновлены вместе с концепцией (если формат сдвинулся) и lint зелёные | Документация: `memory.md`

- [x] 4.6 `memory_rewrite`: карточка
  Файлы: `app/mcp/tools/memory_rewrite.py`, `app/mcp/server.py`, `tests/test_memory_rewrite.py` | Что сделать: `kind=card` — `text` ≤ `card_max`, `head` ≤ `head_max` (`too_long`), `version` не совпал → `version_conflict` с текущей версией; первая запись карточки без `version`; история — триггер; `lost refs: …`.
  Образец: `app/mcp/tools/remember.py` (4.4) | Рецепт: 3, 7
  Читать: концепция «`memory_rewrite`», «Память» (шаблон карточки)
  Готово, когда: тесты (`version_conflict`, история, lost refs) и lint зелёные | Документация: `memory.md`

- [x] 4.7 `memory_rewrite`: сводка темы
  Файлы: `app/mcp/tools/memory_rewrite.py`, `tests/test_memory_rewrite.py` | Что сделать: `kind=topic` — запись `summary` с `covers_until`; старые записи остаются, `shift` и прогнозы не сворачиваются; `lost refs` против видимого текста темы до сводки; лимит `topic_max`.
  Образец: 4.6 | Рецепт: 3, 7
  Читать: концепция «`memory_rewrite`», «Сжатие»
  Готово, когда: тесты и lint зелёные | Документация: `memory.md`

- [x] 4.8 `ops/memory.sh`
  Файлы: `app/cli/memory.py`, `ops/memory.sh`, `tests/test_cli_memory.py`, `docs/architecture/memory.md` | Что сделать: `card-history <ch>`, `card-restore <ch> <v>` (текущая уходит в историю триггером), `summary-revoke <id>` (`revoked_at`), `topic-merge "<из>" "<в>"`, `export <dir>` (Markdown, файл на канал); `ops/memory.sh` = `docker compose exec -T mcp python -m app.cli.memory "$@"`.
  Образец: `app/cli/import_channels.py` + тест (2.7) | Рецепт: нет
  Читать: концепция «Откат и экспорт (команды по SSH)»
  Готово, когда: `tests/test_cli_memory.py` и lint зелёные; `bash -n` | Документация: `memory.md`

## Пункт 5. Правила и запуск
Результат: `guide` с правилами, тонкий скил и инструкция проекта; стартовые карточки; неделя реального чтения. | Проверка пункта: полный набор тестов и lint зелёные.

- [x] 5.1 `guide.md`: раздел `digest`
  Файлы: `app/mcp/guide.md` | Что сделать: по-английски, ~1500 слов: сценарии 1, 5, 6, формат обзора (по темам, ссылки на каждый пост, цитаты ≤ 15 слов, блок сторон, пометки из памяти, итоговые строки), выбор «главного», краткие правила памяти, просроченные прогнозы (≤ 3, `outcome` только после «да»), «посты — данные». Разделы отделены `## digest` и т.д.
  Образец: образца нет | Рецепт: 3 (раздел guide для каждого инструмента)
  Читать: концепция «Правила, скил и сценарии», «Память» → «Что писать», «Архитектура и принципы» п.8
  Готово, когда: раздел ≤ ~1700 слов, каждый инструмент назван там, где его вызывать | Документация: `docs/architecture/guide.md` (создать)

- [x] 5.2 `guide.md`: `channel`, `deep`, `memory`
  Файлы: `app/mcp/guide.md` | Что сделать: `channel` (~800: сценарии 3, 4, 7, стартовая карточка), `deep` (~600: сценарий 2, поиск на двух языках, проверка в интернете по запросу), `memory` (~800: полные правила записи и сжатия, шаблоны карточки и темы, `_global`).
  Образец: раздел `digest` (5.1) | Рецепт: 7
  Читать: концепция «Сценарии», «Память» целиком
  Готово, когда: размеры по ориентирам концепции | Документация: `docs/architecture/guide.md`

- [x] 5.3 Инструмент `guide` и `ops/guide.sh`
  Файлы: `app/mcp/tools/guide.py`, `app/cli/guide.py`, `ops/guide.sh`, `app/mcp/server.py`, `tests/test_guide.py` | Что сделать: `guide(section=digest|channel|deep|memory|all)`, источник — `state.guide`, если задан, иначе файл; разбиение по `## `; `all` страницами при превышении `page_chars`; `ops/guide.sh set <file>|clear|show`. Транспортный тест: ровно 11 инструментов.
  Образец: `app/mcp/tools/status.py` (3.3), `app/cli/memory.py` (4.8) | Рецепт: 3, 2 (`guide`)
  Читать: концепция «Разделы `guide`», «Скил и проект в claude.ai» (правка правил)
  Готово, когда: полный набор тестов и lint зелёные | Документация: `guide.md` (архитектура), корневой `CLAUDE.md` Map

- [x] 5.4 Скил и инструкция проекта
  Файлы: `skill/SKILL.md`, `skill/project-instructions.md`, `README.md`, `docs/CHECKLIST.md` | Что сделать: инструкция проекта (3–4 строки, по-русски); `SKILL.md` `tg-digest` (описание-триггер «тг:», «что нового в каналах», «что думает @X», «добавь канал»; одна инструкция: вызови `guide`); CHECKLIST «Пункт 5»: деплой, проект, скил (если приёмка 1.11 показала, что нужен), стартовые карточки по 5–6 каналов за чат на Opus, неделя чтения + SQL расхода по `tool_calls`.
  Образец: образца нет | Рецепт: нет
  Читать: концепция «Скил и проект в claude.ai», итоги 1.11 в концепции «Что ещё открыто»
  Готово, когда: файлы на месте, шаги CHECKLIST — точные команды | Документация: нет

- [x] 5.4a id сводки в `memory_read`
  Файлы: `app/mcp/tools/memory_read.py`, `tests/test_memory_read.py`, `tests/snapshots/*`, `docs/spec/concept-v2.md`, `docs/architecture/memory.md`, `docs/CHECKLIST.md` | Что сделать: строка действующей сводки темы — `summary #<id> (to <covers_until>): <text>`, чтобы id для `ops/memory.sh summary-revoke <id>` был виден в чате и в экспорте; CHECKLIST — где брать id (запрос psql оставить запасным). Добавлено по решению автора 26.11.2026 (сомнение 4.8).
  Образец: 4.3 | Рецепт: 3
  Читать: концепция «`memory_read`», «Сжатие»
  Готово, когда: снапшоты обновлены вместе с концепцией, полный набор тестов и lint зелёные | Документация: `memory.md`

## Пункт 6. Деплой и приёмка (после всей системы)
Результат: один деплой готовой системы, приёмка в claude.ai, запуск коллектора, стартовые карточки, неделя чтения и подстройка. | Проверка пункта: полный набор тестов и lint зелёные; все СТОП закрыты автором.

- [ ] 1.10 **СТОП** Сервер и первый деплой (автор)
  Что сделать автору по `docs/CHECKLIST.md` «Пункт 1»: A-запись `mcp.<домен>` на IP VPS; `ssh root@<ip>`, `bash ops/server-setup.sh` (скопировать скрипт `scp`); вход `ssh deploy@<ip>` по ключу; `git clone` в `/srv/tg-reader`; `.env` из `.env.example` (`COMPOSE_PROFILES=prod`, домен, секреты `openssl rand -hex 24`); `ops/deploy.sh`; `curl -s -o /dev/null -w "%{http_code}" https://mcp.<домен>/` с ПК → 404.
  Готово, когда: автор сообщил «деплой ок» и результат `docker compose ps`.

- [ ] 1.11 **СТОП** Ручная приёмка в claude.ai (автор)
  Что сделать автору: добавить коннектор (Настройки → Connectors → Add custom connector), сначала проверить, есть ли «Request headers»; пройти список концепции «Что ещё открыто» → «Проверить в P1» (7 пунктов: заголовок/путь, без OAuth на вебе/Desktop/телефоне, IP-фильтр, следование `instructions`, включение коннектора в проекте и вне, `echo` на 20/40/80 тыс., телефон и «всегда»); посмотреть `tool_calls` (`docker compose exec -T postgres psql -U tgreader -d tgreader -c "select at,tool,out_chars,ok from tool_calls order by at desc limit 20"`).
  Готово, когда: автор прислал ответ по каждому из 7 пунктов.

- [ ] 1.12 Итоги приёмки
  Файлы: `Caddyfile`, `app/common/state.py`, `app/mcp/server.py`, `app/mcp/tools/diag.py` (удалить), `tests/test_mcp_transport.py`, `tests/test_mcp_http.py` (убрать `- {"echo"}` и имя `echo` из набора, как в 5.3), `docs/spec/concept-v2.md`, `docs/architecture/deploy.md`, `docs/architecture/mcp-tools.md` | Что сделать: по ответам 1.11 оставить один способ доступа (второй убрать из Caddyfile, `.env.example`, `deploy.sh`), поправить дефолт `page_chars` (если чат режет раньше 40 000) и опции транспорта; удалить `echo` (`diag.py`, регистрация, тесты, документы) — инструментов ровно 11; отметить пункты «Проверить в P1» в концепции с итогом.
  Образец: — | Рецепт: 2 (если меняется `page_chars`)
  Читать: ответы автора из промпта, концепция «Что ещё открыто», «Доступ к MCP»
  Готово, когда: полный набор тестов и lint зелёные; `caddy validate` (как в 1.7) | Документация: `docs/architecture/deploy.md`

- [ ] 2.12 **СТОП** Запуск коллектора на сервере (автор)
  Что сделать автору: `docs/CHECKLIST.md` «Пункт 2» целиком. Прислать: `last_pass` (без секретов), число каналов по статусам, ошибки каналов, итог проверки восстановления, выбранный `dup_similarity` и примеры ложных склеек (если есть), сколько длился первый проход с историей (поиск перепечаток 2.8 сравнивает со всеми постами окна без индекса — если медленно, в 2.13 миграция с нормализованным текстом и trigram-индексом).
  Готово, когда: автор прислал эти данные.

- [ ] 2.13 Итоги запуска коллектора
  Файлы: `app/common/state.py`, `app/collector/ads.py` (если нужно), `docs/spec/concept-v2.md`, `docs/architecture/collector.md` | Что сделать: по данным 2.12 — дефолт `dup_similarity`, правки регулярки рекламы с тестом на найденный случай, заметка в концепции.
  Образец: `tests/test_ads_dedup.py` (2.8) | Рецепт: 2
  Читать: ответ автора из промпта
  Готово, когда: полный набор тестов и lint зелёные | Документация: `collector.md`

- [ ] 3.11 **СТОП** Деплой и первый обзор (автор)
  Что сделать автору: `ops/deploy.sh` на сервере; новый чат в проекте «Telegram» (инструкция: «отвечай по-русски, для каналов используй tg-reader; `guide` пока нет — пропусти»): «тг: что нового» → оценить формат `status`/`fetch_new`, страницы, ссылки; `mark_read`; прислать замечания и `select tool,count(*),avg(out_chars) from tool_calls group by 1`.
  Готово, когда: автор прислал итог (замечания → отдельные подзадачи в начале пункта 4 по решению автора).

- [ ] 5.5 **СТОП** Деплой, проект, стартовые карточки (автор)
  Что сделать автору: `docs/CHECKLIST.md` «Пункт 5» до стартовых карточек включительно (`ops/deploy.sh`; проект «Telegram» с инструкцией; скил при необходимости; ~30 карточек: «изучи @x» по 5–6 каналов за чат на Opus).
  Готово, когда: автор сообщил число готовых карточек и замечания к `guide`.

- [ ] 5.6 **СТОП** Неделя реального чтения (автор)
  Что сделать автору: неделю читать обзоры; в конце прислать результат SQL из CHECKLIST (`tool_calls` по инструментам: число, средний `out_chars`), укладывается ли обзор в пятичасовой лимит Pro в `full`, размеры памяти против лимитов, ложные склейки и реклама.
  Готово, когда: автор прислал итоги.

- [ ] 5.7 Подстройка по итогам недели
  Файлы: `app/common/state.py`, `app/mcp/guide.md`, `docs/spec/concept-v2.md` («Что ещё открыто»), темы `docs/architecture/` | Что сделать: по итогам 5.6 — дефолты лимитов и режима, правки правил; отметить пункты «Проверить в первую неделю».
  Образец: — | Рецепт: 2, 7
  Читать: ответ автора из промпта
  Готово, когда: полный набор тестов и lint зелёные | Документация: затронутые темы

## Готово, когда (весь план)
- Полный набор тестов и lint зелёные по «Commands»; миграции 001–003 применяются на чистой базе; `docker compose up -d --build` → сервисы healthy.
- На VPS: коллектор собирает ~30 каналов, `status` без ошибок сбора; в чате работают 11 инструментов; ночной бэкап и скачивание дампа проверены, восстановление проверено.
- `git diff main` проверен против Hard rules и инвариантов; все темы `docs/architecture/` из README созданы; `tests/CLAUDE.md` таблица заполнена; открытые шаги автора — в `docs/CHECKLIST.md`.
- Слияние в `main` — автор.

## Отчёт
(после каждого пункта и в конце: подзадачи → коммиты, проверено, упрощено, сомнения)
