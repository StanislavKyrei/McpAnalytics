# Чек-лист: что сделать самому

Документ для автора проекта. Шаги по порядку. Команды — для Windows (PowerShell или Git Bash) из папки `D:\Project\McpAnalytics`; Python на хосте не нужен, всё выполняется через `docker compose`. Секреты не вставляйте в чат, issues и коммиты.

## 0. До запуска `/task`

- [ ] Переименовать папку `claude-setup` в `.claude` (команды `/task`, `/auto`, агенты, настройки): PowerShell `Rename-Item claude-setup .claude` или Git Bash `mv claude-setup .claude`.
- [ ] Инициализировать репозиторий и сделать первый коммит в `main`:
  ```
  git init -b main
  git add .
  git commit -m "Каркас проекта: концепция v2, команды Claude Code"
  ```
- [ ] Создать приватный репозиторий на GitHub и привязать: `git remote add origin <url>`, `git push -u origin main`.
- [ ] Открыть Claude Code в этой папке и проверить, что видны команды `/task` и `/auto` (`/help` или ввод `/`).
- [ ] Запустить на самой сильной модели: `/task docs/requests/P1-mvp.md`.

## 1. Пункт 1: сервер и первый деплой

Нужен VPS: Ubuntu LTS (22.04 или 24.04), 1 vCPU, 2 ГБ RAM, 30 ГБ диска. Ниже `<ip>` — IP сервера, `<домен>` — ваш домен. Команды с ПК — в PowerShell или Git Bash, команды на сервере — в SSH-сессии.

- [ ] **A-запись.** У регистратора домена: запись `A` для `mcp.<домен>` → `<ip>`. Проверка с ПК: `nslookup mcp.<домен>` показывает `<ip>` (может занять до часа). Без неё Caddy не получит сертификат.
- [ ] **Ключ SSH на ПК.** Если нет `~\.ssh\id_ed25519.pub`: `ssh-keygen -t ed25519`.
- [ ] **Первый вход под root по ключу.** Проще всего указать публичный ключ при создании VPS в панели провайдера. Иначе (вход по паролю) с ПК в PowerShell:
  ```
  type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh root@<ip> "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
  ```
  Проверка: `ssh root@<ip>` входит без пароля. Без ключа у root скрипт остановится и ничего не закроет.
- [ ] **Скрипт настройки.** С ПК из папки проекта: `scp ops/server-setup.sh root@<ip>:/root/`, затем `ssh root@<ip>` и на сервере `bash /root/server-setup.sh`. Скрипт создаёт пользователя `deploy` (uid 1000) с вашим ключом и `sudo` без пароля, swap 2 ГБ, Docker с compose, ufw (открыты только SSH, 80, 443), папку `/srv/tg-reader`, а в конце запрещает вход по паролю и под root. Повторный запуск безопасен (`sudo bash /root/server-setup.sh` под `deploy`). Если скрипт остановился с `ERROR:` — сделать, что написано, и запустить снова.
- [ ] **Проверка входа — не закрывая сессию root.** В новом окне: `ssh deploy@<ip>`, там `sudo -n true && docker compose version` — без ошибок. Только после этого закрыть сессию root. Вход `ssh root@<ip>` теперь отклоняется — так и должно быть.
- [ ] **Доступ сервера к репозиторию** (репозиторий приватный). На сервере под `deploy`: `ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519`, затем `cat ~/.ssh/id_ed25519.pub`. На GitHub: репозиторий → Settings → Deploy keys → Add deploy key, вставить ключ, права записи не давать.
- [ ] **Клон.** На сервере: `git clone git@github.com:<аккаунт>/<репозиторий>.git /srv/tg-reader` (на вопрос о ключе хоста GitHub ответить `yes`). Ветка — та, где лежит готовый пункт 1 (`main` после слияния; иначе `git -C /srv/tg-reader checkout <ветка>`).
- [ ] **`.env`.** На сервере (секреты генерируются сразу в файл и на экран не выводятся):
  ```
  cd /srv/tg-reader
  cp .env.example .env
  chmod 600 .env
  sed -i "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(openssl rand -hex 24)/; s/^MCP_PATH_SECRET=$/MCP_PATH_SECRET=$(openssl rand -hex 24)/; s/^MCP_TOKEN=$/MCP_TOKEN=$(openssl rand -hex 24)/" .env
  nano .env
  ```
  В `nano` заменить `MCP_DOMAIN=mcp.example.com` на `mcp.<домен>`; `COMPOSE_PROFILES=prod` и `ALLOWED_IPS` оставить как есть; `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` — в пункте 2. Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(POSTGRES_PASSWORD|MCP_PATH_SECRET|MCP_TOKEN)=/{print $1, length($2)}' .env` → у каждого `48`. Пустой `MCP_PATH_SECRET` открыл бы MCP по адресу `//mcp` — деплой с секретом короче 32 символов не запустится. `POSTGRES_PASSWORD` после первого деплоя в `.env` не менять: Postgres читает его только при создании тома базы, новая строка в `.env` лишь закроет `mcp` и `collector` вход в базу. Сменить пароль — только через `\password tgreader` в `psql`, затем `.env` (порядок — `docs/architecture/deploy.md`, таблица переменных, `POSTGRES_PASSWORD`).
- [ ] **Деплой.** На сервере: `cd /srv/tg-reader && ops/deploy.sh` (если «Permission denied» — `bash ops/deploy.sh`), затем `docker compose ps` — `postgres`, `mcp` в состоянии `healthy`, `caddy` — `running`. Здесь и дальше запускать и обновлять сервисы только через `ops/deploy.sh`: только он проверяет длину секретов, а ручной `docker compose up` поднимет Caddy и с пустым секретом — MCP будет открыт (A20). Если шаг ниже велит `docker compose up -d <сервис>` после правки `.env`, сначала проверить секреты командой `awk` из шага «`.env`» (у каждого `48`).
- [ ] **Проверка снаружи.** С ПК: `curl -s -o /dev/null -w "%{http_code}" https://mcp.<домен>/` → `404` (сертификат получен, без секрета доступа нет; в PowerShell писать `curl.exe`). Сообщить Claude «деплой ок» и вывод `docker compose ps`.
- [ ] **Приёмка в claude.ai (1.11).** Если что-то не так при подключении коннектора:
  - (а) **Кому отказано.** На сервере в `/srv/tg-reader`:
    ```
    docker compose logs --no-log-prefix --since 1h caddy | grep '"status":404' | grep -o '"remote_ip":"[^"]*"' | sort | uniq -c
    ```
    Лог Caddy — JSON без пути запроса и без `Authorization`; команда выводит только IP и число отказов. IP вида `172.x` или `10.x` — Docker подменил адрес клиента: фильтр так работать не будет, сообщить Claude.
  - (б) **Коннектор не подключается, а в логе 404 с IP вне `160.79.104.0/21 153.61.208.0/20`** (бывало, что коннекторы ходили не с опубликованных адресов): в `nano .env` временно `ALLOWED_IPS=0.0.0.0/0` (секрет всё равно защищает), `docker compose up -d caddy`, вызвать `status` из чата, найти IP чата командой (а) без `grep '"status":404'`; затем вернуть в `.env` фильтр с нужным диапазоном (опубликованные плюс найденный) и снова `docker compose up -d caddy`. Найденный диапазон сообщить Claude.
  - (в) **«Request headers»** в диалоге «Add custom connector» — бета, видна не всем. Значение: `Bearer <token>` (слово `Bearer`, пробел, токен из `MCP_TOKEN`). Раздела нет — подключать по адресу с секретом в пути `https://mcp.<домен>/<MCP_PATH_SECRET>/mcp`.
  - (г) **Следует ли чат `instructions` сервера** (от этого зависит, нужен ли скил в пункте 5). Новый чат вне проектов, запрос «тг: сколько непрочитанного?» → Claude первым вызывает `guide`, затем `status`. Проверка на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok FROM tool_calls ORDER BY at DESC LIMIT 10"` → у самого раннего вызова этого чата `tool` = `guide`. Сообщить Claude, вызвал ли чат `guide` сам.
- [ ] Остановить старую систему (`D:\Project\Analytics` на старом сервере) до запуска нового коллектора: аккаунт тот же, две сессии одновременно нельзя.

## 2. Пункт 2: запуск коллектора

Система уже развёрнута в пункте 1: `collector` запущен, но без `TG_API_ID`/`TG_API_HASH` и сессии в Telegram не ходит — ждёт. Порядок ниже важен: аккаунт тот же, что у старой системы, две сессии одновременно нельзя. Команды «на сервере» — под `deploy` в папке проекта: `ssh deploy@<ip>`, затем `cd /srv/tg-reader`. Запросы `psql` ниже только читают базу, если не сказано иное. Время в базе и логах — UTC (Тбилиси = UTC+4).

- [ ] **Подготовить заранее.**
  - `api_id` и `api_hash`: my.telegram.org → войти номером аккаунта-коллектора → API development tools → (если приложения нет: заполнить App title и Short name, Create application) → поля `App api_id` и `App api_hash`. Хранить только в `.env` на сервере.
  - SIM-карта аккаунта активна (придёт код), пароль 2FA известен.
  - Файл `channels.csv` в папке проекта на ПК (он в `.gitignore`), по образцу `ops/channels.example.csv`: первая строка `target,groups,side`, дальше по строке на канал. `target` — `@username`, `t.me/username` или инвайт `https://t.me/+…`; `groups` — группы через `;`; `side` — сторона (`ru_state`, `ru_opposition`, `ua`, `us`, `eu`, `cn`, …) или пусто. Редактировать в Блокноте или VS Code, кодировка UTF-8, разделитель — запятая (Excel с русской локалью сохраняет CSV через `;` — так не подойдёт).
- [ ] **Остановить старую систему.** `ssh deploy@<IP старого сервера>`, затем `cd /opt/geo && docker compose down` (без `-v`); `docker compose ps` — пусто. Там же `crontab -e` → удалить строку с `/opt/geo` (ночной бэкап старой системы), сохранить.
- [ ] **Завершить сессию старой системы.** В Telegram аккаунта-коллектора (телефон или Desktop): Настройки → Устройства → в списке активных сеансов — сеанс старого сервера (его IP / название приложения старой системы) → «Завершить сеанс». Кнопку «Завершить все другие сеансы» не нажимать.
- [ ] **`TG_API_ID`/`TG_API_HASH` в `.env`.** На сервере: `nano .env`, дописать значения в строки `TG_API_ID=` и `TG_API_HASH=` (без кавычек и пробелов). Необязательно: `HEALTHCHECK_URL=` — адрес пинга «сбор жив», например healthchecks.io → Add Check → Period 30 minutes, Grace 30 minutes → скопировать ping URL; письмо придёт, если проходы прекратятся. Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^TG_API_(ID|HASH)=/{print $1, length($2)}' .env` → у `TG_API_ID` не `0`, у `TG_API_HASH` — `32`.
- [ ] **Повторный деплой.** На сервере: `ops/deploy.sh` — система уже работает, скрипт сделает дамп, `git pull` и пересоздаст `collector` с новыми переменными. В конце `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`. `docker compose logs --tail 5 collector` → строка `TG_API_ID, TG_API_HASH or the session file is missing; waiting.` — сессии ещё нет, так и должно быть.
- [ ] **Вход в Telegram.** На сервере: `ops/login.sh` → `Phone number (international format):` — номер вида `+995…`; `Login code from Telegram (hidden):` — код из Telegram (или SMS); `2FA password (hidden):` — пароль. Код и пароль на экране не видны. Итог: `Logged in. Session saved to /session/tg.session (mode 600).` Строка `ERROR: login failed (…)` — проверить номер и код, запустить снова. Скрипт сам останавливает коллектор перед входом и запускает его после (строки `==> stop collector`, `==> start collector`; перезапускать коллектор вручную не нужно); строка `WARNING: collector did not start` — выполнить `docker compose up -d collector`. Через минуту `docker compose logs --since 2m collector` → строка `pass done: 0 new posts, 0 channel errors`. Позже, если сессия умерла (отозвана в «Устройствах» и т. п.): первая строка `status` — `last pass … (FAILED: …; check the session: ops/login.sh)`, `docker compose ps collector` — `unhealthy`, `ops/deploy.sh` падает на `--wait`, пока не выполнен `ops/login.sh` — войти им снова тем же порядком.
- [ ] **Импорт каналов.** С ПК из папки проекта: `scp channels.csv deploy@<ip>:/srv/tg-reader/`. На сервере: `ops/import-channels.sh channels.csv; date -u` → строки `added <канал>` (инвайты показаны как `#<номер>`), итог `N added, 0 already known` и текущее время UTC — записать его: это начало первого прохода с историей. Строки `ERROR line N: …` и `Nothing imported` — ничего не записано: исправить строку N в файле на ПК, скопировать снова, повторить (повтор дублей не создаёт). После импорта: `rm channels.csv` на сервере (в файле могут быть инвайты).
- [ ] **Проверка `last_pass`.** Коллектор проходит по каналам: где аккаунт уже состоит — сразу грузит историю за 30 дней; где нет — вступает по одному за проход (раз в 20 минут) и не больше 15 в сутки (`join_per_pass`, `join_per_day`), поиск по имени — не больше 5 за проход; строки `channel … waits: join limit reached` и `… waits: resolve limit reached` — норма, очередь видна в `status` (строка `joins`) и `channels`. Следить: `docker compose logs -f collector` (выход — Ctrl+C), дождаться `pass done`. Затем:
  - `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT jsonb_pretty(value) FROM state WHERE key = 'last_pass'"` → `at` — время конца прохода (UTC), `new_posts`, `errors` — `{}` или ошибки по каналам;
  - каналы по статусам: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT status, count(*) FROM channels GROUP BY status ORDER BY status"` → почти все `active`, остальные `new`/`joining` (ждут вступления);
  - ошибки каналов: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT COALESCE(username, title, '#' || id) AS channel, status, error FROM channels WHERE error IS NOT NULL ORDER BY id"`;
  - сколько длился первый проход с историей: `docker compose logs -t --no-log-prefix collector | grep -E "active$|pass done" | head -n 60` → время первой строки `pass done` после строк `channel … active` минус время импорта из шага выше;
  - `docker compose ps collector` → `healthy`.
- [ ] **Ночной бэкап (cron).** На сервере: `crontab -e` (при первом запуске выбрать `nano`), добавить строку и сохранить:
  ```
  30 2 * * * /srv/tg-reader/ops/backup.sh >>"$HOME/backup.log" 2>&1
  ```
  Время — по часам сервера (обычно UTC: 02:30 UTC = 06:30 Тбилиси; проверить `timedatectl`). Проверка: `crontab -l` показывает строку. Первый дамп сразу, не дожидаясь ночи: `ops/backup.sh` → `backups/nightly-<время>.dump (<размер>)`. На следующий день: `tail -n 3 ~/backup.log` — новая строка с дампом, без `ERROR`.
- [ ] **Дамп на ПК (`pull-backup.sh`).** Нужен WSL. Если его нет: PowerShell от администратора → `wsl --install`, перезагрузка, задать имя и пароль пользователя Ubuntu. Один раз дать WSL ключ SSH (в WSL, `<имя>` — пользователь Windows):
  ```
  install -d -m 700 ~/.ssh
  cp /mnt/c/Users/<имя>/.ssh/id_ed25519 ~/.ssh/ && chmod 600 ~/.ssh/id_ed25519
  ssh deploy@<ip> true
  ```
  (на вопрос о ключе хоста ответить `yes`). Затем в WSL: `cd /mnt/d/Project/McpAnalytics && ops/pull-backup.sh deploy@<ip>` (если «Permission denied» — `bash ops/pull-backup.sh deploy@<ip>`) → путь и размер дампа, в конце `Done.`. Дамп лежит в `~/tg-reader-backups` WSL (в Проводнике: `\\wsl$\Ubuntu\home\<пользователь WSL>\tg-reader-backups`). Проверка на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT value FROM state WHERE key = 'backup_pulled_at'"` → только что (UTC).
- [ ] **Проверка восстановления.** На сервере: `ops/restore.sh backups/nightly-<время>.dump` (имя — из вывода `ops/backup.sh` или `ls -t backups/`), на вопрос `Type the database name to continue:` ввести `tg_restore_check`. Второй аргумент не указывать: `tgreader` — рабочая база. Скрипт выводит число каналов и постов в проверочной базе. Сравнить:
  ```
  docker compose exec -T postgres psql -U tgreader -d tg_restore_check -c "select count(*) from posts"
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "select count(*) from posts"
  ```
  В проверочной не 0 и не больше, чем в рабочей (рабочая могла вырасти после дампа). Затем удалить проверочную: `docker compose exec -T postgres dropdb -U tgreader tg_restore_check`.
- [ ] **Через сутки: подбор `dup_similarity`.** Перепечатка — пост ≥ 200 символов без ссылок, хэштегов и эмодзи, из другого канала в пределах 7 дней, с похожестью `similarity` ≥ `dup_similarity` (сейчас 0,8). Пары-кандидаты с похожестью 0,6–0,9 — на сервере вставить блок ниже целиком, от первой строки до последней `SQL`. `\set days 1` — проверяются посты последних суток против всех в пределах 7 дней (секунды); `7` — за неделю, но заметно дольше. Ничего не меняет: временная таблица исчезает с выходом.

```
docker compose exec -T postgres psql -U tgreader -d tgreader <<'SQL'
\set days 1
CREATE TEMP TABLE t AS
SELECT p.id, p.channel_id, p.date, COALESCE(p.dup_of, p.id) AS orig,
       COALESCE(c.username, c.title, '#' || c.id) || '/' || p.msg_id AS ref,
       btrim(regexp_replace(regexp_replace(regexp_replace(p.text,
         '(https?://|www\.|t\.me/)\S*|#\w+', ' ', 'gi'),
         '[\u2190-\u2BFF\u20E3\uFE0F\u200D\U0001F000-\U0001FAFF]', '', 'g'), '\s+', ' ', 'g')) AS norm
  FROM posts p JOIN channels c ON c.id = p.channel_id
 WHERE p.date > now() - interval '1 day' * (:days + 7) AND char_length(p.text) >= 200;
DELETE FROM t WHERE char_length(norm) < 200;
CREATE INDEX ON t USING gin (norm gin_trgm_ops);
ANALYZE t;
SET pg_trgm.similarity_threshold = 0.6;
SELECT round(similarity(x.norm, y.norm)::numeric, 2) AS sim, x.orig = y.orig AS merged,
       x.ref AS a, y.ref AS b, left(x.norm, 60) AS a_text, left(y.norm, 60) AS b_text
  FROM t x JOIN t y ON y.norm % x.norm AND y.channel_id <> x.channel_id
   AND y.date BETWEEN x.date - interval '7 days' AND x.date + interval '7 days'
   AND (y.date < x.date OR y.date = x.date AND y.id < x.id)
 WHERE x.date > now() - interval '1 day' * :days
   AND similarity(x.norm, y.norm) <= 0.9
 ORDER BY sim DESC LIMIT 100;
SQL
```

  Колонки: `sim` — похожесть; `merged` — `t`, если пара уже склеена при текущем пороге; `a`, `b` — посты `канал/номер`; `a_text`, `b_text` — начало текста. Полный текст поста: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT p.text FROM posts p JOIN channels c ON c.id = p.channel_id WHERE COALESCE(c.username, c.title, '#' || c.id) = '<канал>' AND p.msg_id = <номер>"`. Порог выбрать так: выше `sim` самой похожей пары разных постов (ложная склейка) и не выше `sim` наименее похожей настоящей перепечатки. Если 0,8 подходит — ничего не менять. Иначе (пример — 0,85):
  ```
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "INSERT INTO state (key, value) VALUES ('dup_similarity', '0.85') ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
  ```
  Проверка: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT value FROM state WHERE key = 'dup_similarity'"` → `0.85`. Действует со следующего прохода, без перезапуска; уже склеенные пары не пересчитываются.
- [ ] **Прислать Claude (для 2.12)** — выводы команд выше, без `.env` и секретов:
  - `last_pass` (`jsonb_pretty`), каналы по статусам, ошибки каналов (шаг «Проверка `last_pass`»);
  - итог проверки восстановления: вывод `ops/restore.sh` и оба `count(*)`;
  - выбранный `dup_similarity` и примеры ложных склеек, если есть (строки запроса пар с `merged` = `t`, где посты на деле разные, — `sim`, `a`, `b`, начала текстов);
  - сколько длился первый проход с историей (время импорта и время первой `pass done`), и были ли в логе `pass skipped` или `pass stopped` (пауза Telegram).

## 5. Пункт 5: проект, стартовые карточки, неделя чтения

Система развёрнута в пункте 1, коллектор работает с пункта 2. Команды «на сервере» — под `deploy` в папке проекта: `ssh deploy@<ip>`, затем `cd /srv/tg-reader`. Запросы `psql` ниже только читают базу. Время в базе — UTC (Тбилиси = UTC+4).

- [ ] **Обновить сервер, только если код менялся.** Отдельный деплой не нужен. Если после пункта 1 Claude менял код (итоги 1.12, 2.13) и правки уже в ветке сервера: на сервере `git fetch -q && git status -sb | head -n 1` → есть `[behind N]` — запустить `ops/deploy.sh`, затем `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`, `caddy` — `running`. Без `[behind …]` ничего не делать.
- [ ] **Проект «Telegram».** claude.ai → Projects → Create project → имя `Telegram` → создать. В проекте: Instructions (инструкции проекта) → вставить содержимое `skill/project-instructions.md` целиком (4 строки) → сохранить. Проверка: новый чат в проекте, «тг: сколько непрочитанного?» → коннектор tg-reader включён (меню инструментов под полем ввода), Claude первым вызывает `guide`, затем `status`; на сервере `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok FROM tool_calls ORDER BY at DESC LIMIT 10"` → у самого раннего вызова этого чата `tool` = `guide`.
- [ ] **Подтверждение пишущих инструментов (A19).** claude.ai → Settings → Connectors → tg-reader → разрешения инструментов: для `channels`, `mark_read`, `remember`, `memory_rewrite` выбрать «спрашивать каждый раз» (не «всегда разрешать»; точные названия пунктов могут отличаться), остальные можно оставить разрешёнными. Иначе текст поста может заставить чат добавить или архивировать канал (коллектор вступит или выйдет личным аккаунтом), записать мусор в память или отметить непрочитанное прочитанным. Проверка: в новом чате проекта «тг: отметь всё прочитанным» → чат спрашивает разрешение перед `mark_read` — отказать. Если раздела разрешений нет, сообщить Claude.
- [ ] **Скил `tg-digest` — только если в приёмке 1.11 (пункт 1, шаг (г)) чат вне проекта не вызвал `guide` сам.** Вызвал — шаг пропустить: скил нужен только для чатов вне проекта. На ПК в PowerShell из папки проекта:
  ```
  New-Item -ItemType Directory -Force $env:TEMP\tg-digest | Out-Null
  Copy-Item skill\SKILL.md $env:TEMP\tg-digest\ -Force
  Compress-Archive -Path $env:TEMP\tg-digest -DestinationPath $env:USERPROFILE\Desktop\tg-digest.zip -Force
  ```
  На рабочем столе появится `tg-digest.zip` (внутри папка `tg-digest` с `SKILL.md`; имя папки совпадает с `name` скила). claude.ai → Settings → Capabilities → Skills → Upload skill → выбрать `tg-digest.zip`, переключатель скила включён. Раздела Skills нет — там же в Capabilities включить «Code execution and file creation». Проверка: новый чат вне проекта, «тг: сколько непрочитанного?» → первым вызван `guide` (тот же запрос к `tool_calls`).
- [ ] **Стартовые карточки (~30 каналов).** Каналы без карточки, на сервере:
  ```
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT COALESCE('@' || c.username, '#' || c.id) AS channel, c.title FROM channels c LEFT JOIN cards k ON k.channel_id = c.id WHERE c.status = 'active' AND k.channel_id IS NULL ORDER BY 1"
  ```
  В проекте «Telegram», модель Opus (выбор модели под полем ввода), новый чат на каждые 5–6 каналов из списка: «Изучи каналы @a, @b, @c, @d, @e: по каждому стартовая карточка, шапка и досье.» (канал без username — как в списке, `#12`). Claude вызывает `guide(channel)`, читает посты, ищет по темам и записывает память. Записывать замечания: что Claude делал не так, как правила `guide`. Затем повторить запрос выше — список пуст или в нём только каналы, где писать нечего. Число готовых карточек: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT count(*) FROM cards WHERE channel_id IS NOT NULL"`.
- [ ] **Прислать Claude (для 5.5):** число готовых карточек и замечания к `guide`.
- [ ] **Неделя чтения.** Обзор — в проекте, каждый раз в новом чате: «тг: что нового» (или «тг: что нового по Китаю»). По ходу отмечать:
  - укладывается ли обзор в лимит пятичасового окна Pro: claude.ai → Settings → Usage, процент окна до и после обзора; упирается в лимит — попросить «тг: что нового, кратко» (режим `brief`) и сравнить;
  - что в обзорах не так (формат, выбор главного, ссылки, записи в память).
  - Правила можно поправить без деплоя: на сервере `ops/guide.sh show > ~/guide.md`, `nano ~/guide.md`, `ops/guide.sh set ~/guide.md` (действует с нового чата); вернуть правила из репозитория — `ops/guide.sh clear`. Такая правка перекрывает `app/mcp/guide.md` и после деплоя: прислать её Claude (для 5.7), а после деплоя с обновлённым `guide.md` выполнить `ops/guide.sh clear`.
  - Неудачная карточка: `ops/memory.sh card-history @x` → `ops/memory.sh card-restore @x <версия>`. Неудачное сжатие темы: `ops/memory.sh summary-revoke <id>`; номер сводки — в строке `summary #<id> (to …)` темы: в чате попросить «покажи тему <тема> канала @x» (`memory_read(topics=[…])`) или посмотреть в выгрузке `ops/memory.sh export`. Запасной способ — запрос на сервере:
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT d.id, CASE WHEN d.channel_id IS NULL THEN '_global' ELSE COALESCE(c.username, '#' || c.id) END AS channel, t.title AS topic, d.covers_until, d.created_at, d.revoked_at FROM dossier d JOIN topics t ON t.id = d.topic_id LEFT JOIN channels c ON c.id = d.channel_id WHERE d.kind = 'summary' ORDER BY d.id DESC LIMIT 20"
    ```
    `id` — номер для `summary-revoke`; `revoked_at` не пусто — сводка уже отменена; `created_at` — UTC.
- [ ] **В конце недели — прислать Claude (для 5.6)** выводы команд ниже (на сервере), без `.env` и секретов:
  - расход по инструментам за 7 дней (`avg_chars` — средний размер ответа, `errors` — ответы `ERROR`):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT tool, count(*) AS calls, round(avg(out_chars)) AS avg_chars, max(out_chars) AS max_chars, sum(out_chars) AS total_chars, count(*) FILTER (WHERE NOT ok) AS errors FROM tool_calls WHERE at > now() - interval '7 days' GROUP BY tool ORDER BY total_chars DESC"
    ```
  - расход по дням (по Тбилиси; `digests` — число `mark_read`, то есть законченных обзоров):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT (at AT TIME ZONE 'Asia/Tbilisi')::date AS day, count(*) AS calls, sum(out_chars) AS chars, count(*) FILTER (WHERE tool = 'mark_read') AS digests FROM tool_calls WHERE at > now() - interval '7 days' GROUP BY 1 ORDER BY 1"
    ```
  - размеры карточек (лимиты: карточка 3500, шапка 800):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT CASE WHEN k.channel_id IS NULL THEN '_global' ELSE COALESCE(c.username, '#' || c.id) END AS channel, length(k.text) AS card, length(k.head) AS head, k.version FROM cards k LEFT JOIN channels c ON c.id = k.channel_id ORDER BY 2 DESC LIMIT 10"
    ```
  - размеры досье (лимиты: досье канала 40 000, тема — сжатие после 4500, приём записей закрыт после 6000); считается так же, как в `memory_read`. Вставить блок ниже целиком, от первой строки до последней `SQL`:

```
docker compose exec -T postgres psql -U tgreader -d tgreader <<'SQL'
WITH active AS (
  SELECT DISTINCT ON (COALESCE(channel_id, 0), topic_id) COALESCE(channel_id, 0) AS ch, topic_id, id, covers_until
    FROM dossier WHERE kind = 'summary' AND revoked_at IS NULL
   ORDER BY COALESCE(channel_id, 0), topic_id, id DESC
), topic AS (
  SELECT COALESCE(d.channel_id, 0) AS ch, d.topic_id, sum(length(d.text)) AS chars
    FROM dossier d LEFT JOIN active a ON a.ch = COALESCE(d.channel_id, 0) AND a.topic_id = d.topic_id
   WHERE d.revoked_at IS NULL
     AND (d.kind = 'shift' OR d.id = a.id
          OR d.kind IN ('entry', 'note') AND (a.id IS NULL OR d.date > a.covers_until))
   GROUP BY 1, 2
)
SELECT CASE WHEN t.ch = 0 THEN '_global' ELSE COALESCE(c.username, '#' || c.id) END AS channel,
       sum(t.chars) AS dossier, count(*) AS topics, max(t.chars) AS biggest_topic,
       count(*) FILTER (WHERE t.chars > 4500) AS over_4500
  FROM topic t LEFT JOIN channels c ON c.id = t.ch
 GROUP BY t.ch, c.username, c.id
 ORDER BY dossier DESC;
SQL
```

  - реклама за неделю — отметить посты, которые на деле не реклама (полный текст — запросом из пункта 2, шаг «Через сутки»):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT COALESCE(c.username, c.title, '#' || c.id) || '/' || p.msg_id AS ref, left(regexp_replace(p.text, '\s+', ' ', 'g'), 80) AS text FROM posts p JOIN channels c ON c.id = p.channel_id WHERE p.is_ad AND p.date > now() - interval '7 days' ORDER BY p.date DESC LIMIT 50"
    ```
  - ложные склейки: блок пар из пункта 2 («Через сутки: подбор `dup_similarity`») с `\set days 7` вместо `\set days 1`; строки с `merged` = `t`, где посты на деле разные;
  - укладывался ли обзор в лимит Pro и в каком режиме (`full` или `brief`); замечания к обзорам.

## Регулярно

- [ ] Раз в неделю скачивать дамп базы на ПК: в WSL `cd /mnt/d/Project/McpAnalytics && ops/pull-backup.sh deploy@<ip>` (как в пункте 2). `status` в чате напомнит, если прошло больше 7 дней.

## Открытые шаги

Сюда `/auto` дописывает ручные шаги, оставшиеся после выполнения плана.

### P3 — после запуска коллектора (к разделу 2)
- [ ] **P3.1.2 (N5).** Если `status` покажет `join flood: until HH:MM`, проверить, что сбор не встал: в следующих проходах строка `last pass … (ok, N new)` обновляется, а у каналов-участников растёт непрочитанное.
- [ ] **P3.1.5 (N5, A7).** Через `recheck_hours` после старта (по умолчанию сутки) вызвать `status` и `channels(action="list")`. В строке `errors` не должно быть `channels check`. Покинутый вручную в Telegram канал должен показать `in queue N`, а закрытый — ошибку CLOSED. Если вся проверка падает ошибкой, записать класс ошибки из `errors` в реестр (N5: что Telegram отвечает на `GetChannelsRequest` покинутого или закрытого канала).
- [ ] **P3.1.6 (N2).** После `channels(action="archive", …)` канал-участник на следующем проходе должен покинуться без ошибки. Если у архивного канала в `channels list` каждый проход висит одна и та же ошибка выхода (удалённый или уже покинутый канал), сообщить: такой канал остаётся с `member=true`.

### P3 — проект claude.ai (к разделу 5)
- [ ] **P3.2.2.** На живых данных сравнить оценку `status` (`full ≈ Xk`) с тем, сколько реально выдал `fetch_new`. Попросить Claude сложить `chars` всех страниц. Если расхождение больше 10 %, сообщить: константы `POST_LINE_CHARS`/`CHANNEL_LINE_CHARS` в `app/mcp/tools/status.py`.
- [ ] **P3.2.5.** При большом непрочитанном (в `status` есть строки `plan …`) проверить сценарий. Claude читает часть через `fetch_new(channels=[…])`, даёт обзор части и ждёт «прочитал» или «дальше». Только после этого он пишет память и вызывает `mark_read` с `scope` вида «часть i/K · группы». Следующую часть сам не начинает. В новом чате снова вызывает `status`.

### P3 — вопросы автору
- [ ] **P3.3.3.** Снапшоты `guide_all*` строятся из OVERRIDE в `tests/test_guide.py`, а не из `app/mcp/guide.md`, поэтому текст `guide.md` снапшотом не закреплён. Решить, нужен ли снапшот самого файла (отдельное задание).
- [ ] **P3.3.1.** В реестре новые находки N6 (`mark_read(before_date)` двигает отметки `paused`/`archived`; исправлено в P4 1.2) и N7 (`resume` канала-участника отвечает «place in queue»). Решить, чинить ли их в следующем задании. A19 в реестре всё ещё говорит `join_per_day` = 10 (теперь 15). В `guide.md` «Adding a channel» осталось «loads the last 30 days», хотя глубина теперь задаётся на канал (`history_days`).

### P4 — после запуска коллектора (к разделу 2)
- [ ] **P4.1.4 (N9).** Проверить вживую, что мёртвая сессия ловится пробой. Это можно сделать при плановой смене сессии или завершив её в Telegram: «Настройки → Устройства». В течение прохода `status` должен показать `last pass HH:MM (FAILED: <Класс>; check the session: ops/login.sh)`, `docker compose ps` — collector `unhealthy`. Записать класс ошибки в реестр (N9). Сетевой сбой на пробе тоже даёт `FAILED` до следующего прохода. Если это мешает, сообщить.
- [ ] **P4.1.6 (N9, A22).** Первый запуск `ops/login.sh` на сервере. Скрипт печатает шаги `==> stop collector`, `==> login`, `==> start collector`, после него коллектор `healthy`. Строка `WARNING: collector did not start` до первого `ops/deploy.sh` — норма (контейнера ещё нет), после деплоя — сообщить.
- [ ] **P4.3.1 (N16).** После архивации закрытого канала-участника в `channels list` у него не должно висеть ошибки выхода, `member` = нет. Если висит ошибка не CLOSED, записать её класс в реестр (N16).

### P4 — проект claude.ai (к разделу 5)
- [ ] **P4.3.3 (A19).** Названия переключателей подтверждения инструментов в настройках коннектора claude.ai не сверены. Если шаг «Подтверждение пишущих инструментов» не совпадает с тем, что видно в настройках, сообщить.

### P4 — вопросы автору
- [ ] **P4.2.4 (N19).** SDK пишет в лог `mcp` полный traceback ошибки инструмента. В тексте psycopg (`DETAIL`) могут оказаться значения строки, в том числе текст памяти. Клиент видит только `Error executing tool …`. Решить, чинить ли в следующем задании: ловить в `calllog.logged` и логировать только имя класса.
- [ ] **P4.3.2 (N17).** При `left N: a, b, … and K more` имена K каналов не названы, а `guide.md` говорит только «ответ с `left N: …` → вызвать снова». Решить, нужна ли подсказка Claude, как получить остальные каналы. Например, повторный `memory_read` без названных каналов или правка `guide.md`.
- [ ] **P4.2.3 (N14).** Строки `tool_calls`, записанные до P4 с хэшем инвайта в аргументах, не вычищены (удалять данные план не разрешал). До первого деплоя таких строк нет. Если журнал успел накопиться, решить, чистить ли его скриптом `ops/`.
