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
- [ ] Создать публичный репозиторий на GitHub (лицензия MIT: файл `LICENSE` уже в проекте, при создании репозитория лицензию не выбирать) и привязать: `git remote add origin <url>`, `git push -u origin main`.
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
- [ ] **Проверка входа — не закрывая сессию root.** В новом окне: `ssh deploy@<ip>`, там `sudo -n true && docker compose version` — без ошибок; `docker version --format '{{.Server.Version}}'` → 25 или выше (нужен Docker Engine ≥ 25: ключ `start_interval` в healthcheck коллектора; скрипт ставит последнюю версию из репозитория Docker, так что обычно это так). Только после этого закрыть сессию root. Вход `ssh root@<ip>` теперь отклоняется — так и должно быть.
- [ ] **Доступ сервера к репозиторию.** Репозиторий публичный: сервер клонирует его и делает `git pull` по HTTPS без входа в GitHub, ключ SSH для GitHub на сервере не нужен.
- [ ] **Клон.** На сервере под `deploy`: `git clone https://github.com/<аккаунт>/<репозиторий>.git /srv/tg-reader`. Ветка — та, где лежит готовый пункт 1 (`main` после слияния; иначе `git -C /srv/tg-reader checkout <ветка>`).
- [ ] **`.env`.** На сервере (секреты генерируются сразу в файл и на экран не выводятся):
  ```
  cd /srv/tg-reader
  cp .env.example .env
  chmod 600 .env
  sed -i "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(openssl rand -hex 24)/; s/^MCP_PATH_SECRET=$/MCP_PATH_SECRET=$(openssl rand -hex 24)/; s/^MCP_TOKEN=$/MCP_TOKEN=$(openssl rand -hex 24)/" .env
  nano .env
  ```
  В `nano` заменить `MCP_DOMAIN=mcp.example.com` на `mcp.<домен>`; `COMPOSE_PROFILES=prod` и `ALLOWED_IPS` оставить как есть; `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` — в пункте 2. Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(POSTGRES_PASSWORD|MCP_PATH_SECRET|MCP_TOKEN)=/{print $1, length($2)}' .env` → у каждого `48`. Пустой `MCP_PATH_SECRET` открыл бы MCP по адресу `//mcp` — деплой с секретом короче 32 символов не запустится. `POSTGRES_PASSWORD` после первого деплоя в `.env` не менять: Postgres читает его только при создании тома базы, новая строка в `.env` лишь закроет `mcp` и `collector` вход в базу. Сменить пароль — только через `\password tgreader` в `psql`, затем `.env` (порядок — `docs/architecture/deploy.md`, таблица переменных, `POSTGRES_PASSWORD`).
- [ ] **Копия `.env` в менеджере паролей.** Секреты живут только в `.env` на сервере: пропал сервер — пропали и они (раздел «Восстановление на новом VPS»). На сервере `cat .env`, скопировать весь текст в защищённую заметку менеджера паролей (например, «tg-reader .env»), затем `clear`. В чат, issues и коммиты не вставлять. Копию обновлять после каждой правки `.env`: `TG_API_ID`/`TG_API_HASH`/`HEALTHCHECK_URL` (пункт 2), `ALLOWED_IPS`, `ops/rotate-secret.sh`.
- [ ] **Деплой.** На сервере: `cd /srv/tg-reader && ops/deploy.sh` (если «Permission denied» — `bash ops/deploy.sh`), затем `docker compose ps` — `postgres`, `mcp` в состоянии `healthy`, `caddy` — `running`. Здесь и дальше запускать и обновлять сервисы через `ops/deploy.sh`: он проверяет длину всех трёх секретов до дампа и сборки. Caddy и сам не стартует, если `MCP_PATH_SECRET` или `MCP_TOKEN` короче 32 символов (A20): он перезапускается по кругу, MCP закрыт, в `docker compose logs caddy` строка `caddy: <ИМЯ> is shorter than 32 characters; …`. Поэтому ручной `docker compose up -d caddy` из шагов ниже безопасен; после него `docker compose ps` — `caddy` `running`, а не `restarting`. `POSTGRES_PASSWORD` проверяет только `ops/deploy.sh`.
- [ ] **Проверка снаружи.** С ПК: `curl -s -o /dev/null -w "%{http_code}" https://mcp.<домен>/` → `404` (сертификат получен, без секрета доступа нет; в PowerShell писать `curl.exe`). Сообщить Claude «деплой ок» и вывод `docker compose ps`.
- [ ] **Внешний монитор MCP (A23).** Изнутри сервера MCP проверяет только Docker; о недоступности снаружи никто не сообщит. В любом бесплатном сервисе HTTP-мониторинга (например, UptimeRobot или Better Stack): монитор HTTP(S) на `https://mcp.<домен>/` (без секрета в адресе: монитор — посторонний сервис), интервал 5 минут, ответ «доступен» — код `404` (именно его отдаёт Caddy без секрета; если сервис не позволяет задать ожидаемый код, выбрать другой), уведомление о сроке SSL-сертификата — за 7 дней (Caddy продлевает его сам задолго до срока; письмо значит, что продление не идёт: `docker compose logs --since 24h caddy`), уведомления — на почту. Монитор видит падение VPS, Caddy и сертификата, но не `mcp` за Caddy (на `/` Caddy отвечает `404` и без `mcp`): `mcp` проверяет Docker (`docker compose ps` → `healthy`), коллектор — пинг `HEALTHCHECK_URL` (пункт 2).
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
- [ ] **`TG_API_ID`/`TG_API_HASH` в `.env`.** На сервере: `nano .env`, дописать значения в строки `TG_API_ID=` и `TG_API_HASH=` (без кавычек и пробелов). Обязательно и `HEALTHCHECK_URL=` — адрес пинга «сбор жив» (коллектор шлёт его после каждого удачного прохода; без него остановку сбора замечаете только вы в чате): healthchecks.io → Add Check → Period 30 minutes, Grace 30 minutes → скопировать ping URL; письмо придёт, если проходы прекратятся или падают (мёртвая сессия, Telegram недоступен). Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(TG_API_ID|TG_API_HASH|HEALTHCHECK_URL)=/{print $1, length($2)}' .env` → у `TG_API_ID` и `HEALTHCHECK_URL` не `0`, у `TG_API_HASH` — `32`. Обновить копию `.env` в менеджере паролей (пункт 1).
- [ ] **Повторный деплой.** На сервере: `ops/deploy.sh` — система уже работает, скрипт сделает дамп, `git pull` и пересоздаст `collector` с новыми переменными. В конце `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`. `docker compose logs --tail 5 collector` → строка `TG_API_ID, TG_API_HASH or the session file is missing; waiting.` — сессии ещё нет, так и должно быть.
- [ ] **Вход в Telegram.** На сервере: `ops/login.sh` → `Phone number (international format):` — номер вида `+995…`; `Login code from Telegram (hidden):` — код из Telegram (или SMS); `2FA password (hidden):` — пароль. Код и пароль на экране не видны. Итог: `Logged in. Session saved to /session/tg.session (mode 600).` Строка `ERROR: login failed (…)` — проверить номер и код, запустить снова. Скрипт сам останавливает коллектор перед входом и запускает его после (строки `==> stop collector`, `==> start collector`; перезапускать коллектор вручную не нужно); строка `WARNING: collector did not start` — выполнить `docker compose up -d collector`. Через минуту `docker compose logs --since 2m collector` → строка `pass done: 0 new posts, 0 channel errors`. Позже, если сессия умерла (отозвана в «Устройствах» и т. п.): первая строка `status` — `last pass … (FAILED: …; check the session: ops/login.sh)`, `docker compose ps collector` — `unhealthy`, `ops/deploy.sh` падает на `--wait`, пока не выполнен `ops/login.sh` — войти им снова тем же порядком.
- [ ] **Импорт каналов.** С ПК из папки проекта: `scp channels.csv deploy@<ip>:/srv/tg-reader/`. На сервере: `ops/import-channels.sh channels.csv; date -u` → строки `added <канал>` (инвайты показаны как `#<номер>`), итог `N added, 0 already known` и текущее время UTC — записать его: это начало первого прохода с историей. Строки `ERROR line N: …` и `Nothing imported` — ничего не записано: исправить строку N в файле на ПК, скопировать снова, повторить (повтор дублей не создаёт). После импорта: `rm channels.csv` на сервере (в файле могут быть инвайты).
- [ ] **Проверка `last_pass`.** Коллектор проходит по каналам: где аккаунт уже состоит — сразу грузит историю за 30 дней; где нет — вступает по одному за проход (раз в 20 минут) и не больше 15 в сутки (`join_per_pass`, `join_per_day`), поиск по имени — не больше 5 за проход; строки `channel … waits: join limit reached` и `… waits: resolve limit reached` — норма, очередь видна в `status` (строка `joins`) и `channels`. Следить: `docker compose logs -f collector` (выход — Ctrl+C), дождаться `pass done`. Затем:
  - `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT jsonb_pretty(value) FROM state WHERE key = 'last_pass'"` → `at` — время конца прохода (UTC), `new_posts`, `errors` — `{}` или ошибки по каналам;
  - каналы по статусам: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT status, count(*) FROM channels GROUP BY status ORDER BY status"` → почти все `active`, остальные `new`/`joining` (ждут вступления);
  - ошибки каналов: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT COALESCE(username, title, '#' || id) AS channel, status, error FROM channels WHERE error IS NOT NULL ORDER BY id"`;
  - сколько длился первый проход с историей: `docker compose logs -t --no-log-prefix collector | grep -E "active$|pass done" | head -n 60` → время первой строки `pass done` после строк `channel … active` минус время импорта из шага выше;
  - `docker compose ps collector` → `healthy`;
  - на healthchecks.io чек в состоянии Up (первый пинг пришёл).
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
       COALESCE(c.username, c.title, '#' || c.id) || '/' || p.msg_id AS ref, p.norm
  FROM posts p JOIN channels c ON c.id = p.channel_id
 WHERE p.date > now() - interval '1 day' * (:days + 7) AND char_length(p.norm) >= 200;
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
  - размеры карточек (лимиты: карточка 4500, шапка 800):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT CASE WHEN k.channel_id IS NULL THEN '_global' ELSE COALESCE(c.username, '#' || c.id) END AS channel, length(k.text) AS card, length(k.head) AS head, k.version FROM cards k LEFT JOIN channels c ON c.id = k.channel_id ORDER BY 2 DESC LIMIT 10"
    ```
  - размеры досье (лимиты: досье канала 100 000, предупреждение с 90 000, тема — сжатие после 4500, приём записей закрыт после 6000); считается так же, как в `memory_read`. Вставить блок ниже целиком, от первой строки до последней `SQL`:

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
- [ ] Письмо healthchecks.io (сбор встал): на сервере `docker compose ps collector` и `docker compose logs --since 1h collector`, в чате `status` — первая строка `last pass …` скажет причину (`check the session: ops/login.sh` — войти заново, пункт 2; `Telegram unreachable` — сеть, проход повторится сам). Письмо внешнего монитора (пункт 1): `ssh deploy@<ip>` не входит — VPS недоступен, писать провайдеру; входит — `docker compose ps` и `docker compose logs --since 1h caddy`.
- [ ] После любой правки `.env` — обновить его копию в менеджере паролей (пункт 1, «Копия `.env`»).

## Восстановление на новом VPS

Если прежний сервер пропал (провайдер, диск, доступ). Нужны: копия `.env` из менеджера паролей, последний дамп на ПК (`~/tg-reader-backups` в WSL, пункт 2 «Дамп на ПК»), домен, ключ SSH на ПК. Если сервер жив, а сломана только база, — шаг «Восстановить базу» ниже на нём же, без остальных шагов.

**Что теряется:** всё записанное после скачанного дампа — память (карточки, досье, прогнозы), обзоры, отметки «прочитано» (уже прочитанное снова станет непрочитанным; в чате — `mark_read` с `before_date`), каналы, добавленные после дампа (добавить снова), правки `state` и `ops/guide.sh set` после дампа, журнал `tool_calls`; дампы на старом сервере, логи, сессия Telegram (файл в томе, в дамп не входит), сертификат (Caddy получит новый сам). **Не теряется:** всё, что в дампе (каналы и группы, посты, память, отметки, `state`); посты, вышедшие после дампа, коллектор догрузит сам — каждый канал продолжает с последнего собранного номера (кроме удалённых в канале).

- [ ] **Сервер.** Новый VPS и шаги пункта 1 от «A-запись» до «Клон» включительно: A-запись `mcp.<домен>` перевести на новый `<ip>`. Старая строка сервера в `~/.ssh/known_hosts` ПК мешает входу по тому же IP — `ssh-keygen -R <ip>`.
- [ ] **`.env` из менеджера паролей.** На сервере: `cd /srv/tg-reader && nano .env`, вставить сохранённый текст целиком, сохранить, `chmod 600 .env`. Проверки — командами `awk` из пунктов 1 («`.env`») и 2 («`TG_API_ID`/`TG_API_HASH` в `.env`»). `POSTGRES_PASSWORD` можно оставить прежний: база создаётся заново и примет его. Копии нет — создать `.env` заново по пункту 1 и 2 (новые секреты: в claude.ai удалить коннектор и добавить снова по новому адресу или токену; новый `HEALTHCHECK_URL` или прежний из healthchecks.io).
- [ ] **Деплой.** `ops/deploy.sh` (первый деплой: без дампа), `docker compose ps` — `postgres`, `mcp`, `collector` `healthy`, `caddy` `running`. С ПК — проверка снаружи (`404`, пункт 1). База пока пустая, коллектор ждёт сессию.
- [ ] **Восстановить базу.** В WSL на ПК: `ls -t ~/tg-reader-backups | head -n 3`, затем `scp ~/tg-reader-backups/<файл>.dump deploy@<ip>:~/`. На сервере: `ops/restore.sh ~/<файл>.dump tgreader`, на вопрос ввести `tgreader`. Скрипт останавливает `collector` и `mcp`, восстанавливает базу одной транзакцией, запускает их снова (`mcp` применит новые миграции) и выводит число каналов и постов. `ERROR: pg_restore failed; tgreader is unchanged` — база не тронута: сообщить Claude текст ошибки. `ERROR: restore done; services not healthy` (через 3 минуты ожидания) здесь ожидаемо, если `docker compose ps` показывает `unhealthy` или `starting` только у `collector`: база восстановлена, но в ней время последнего прохода из дампа, а сессии ещё нет — коллектор станет `healthy` после входа и первого прохода (следующий шаг). Число каналов и постов тогда — запросами `count(*)` из пункта 2 («Проверка восстановления») и `SELECT count(*) FROM channels`. Затем `rm ~/<файл>.dump`.
- [ ] **Вход в Telegram.** В Telegram аккаунта-коллектора: Настройки → Устройства → завершить сеанс старого сервера (его файл сессии остался на потерянном диске). Затем на сервере `ops/login.sh` (как в пункте 2, «Вход в Telegram»). Через несколько минут `docker compose logs --since 10m collector` → `pass done: …` (первый проход дольше обычного: догружает посты после дампа), `docker compose ps collector` → `healthy` (до 5 минут после `pass done`).
- [ ] **Если вошли другим аккаунтом** (прежний недоступен): каналы в базе хранят ключ доступа (`access_hash`) прежнего аккаунта, у нового он другой, и на первом проходе каналы уходят в `error` с текстом `канал закрыт для аккаунта`. В чате `channels(action="list")`, затем для каждого такого канала — «тг: верни канал @x» (`resume`): канал встанет в очередь, коллектор найдёт его заново по username (не больше 5 поисков за проход) или по сохранённому инвайту и вступит новым аккаунтом (не больше 15 в сутки: ~30 каналов — 2–3 дня), затем догрузит посты с последнего собранного номера; отметки «прочитано» и память останутся. Текст `дубль канала #N` — этот канал уже есть в базе строкой `#N`: строку с этой ошибкой архивировать (`channels(action="archive")`), строка `#N` остаётся. Канал без username и без инвайта новый аккаунт не найдёт — после `resume` он снова `канал закрыт для аккаунта`: сообщить Claude (новый инвайт через `channels add` даст вторую строку того же канала и ошибку `дубль канала #N`).
- [ ] **Хвосты.** Ночной бэкап — строка `crontab` из пункта 2 (на новом сервере её нет); `ops/backup.sh` — первый дамп сразу; в WSL `ops/pull-backup.sh deploy@<ip>`. Коннектор claude.ai при прежних домене и секретах работает без изменений: в новом чате `status` — первая строка без `FAILED`. Внешний монитор и healthchecks.io менять не нужно, если домен и `HEALTHCHECK_URL` прежние.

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
- [ ] **P4.1.4 (N9).** Проверить вживую, что мёртвая сессия ловится пробой. Это можно сделать при плановой смене сессии или завершив её в Telegram: «Настройки → Устройства». В течение прохода `status` должен показать `last pass HH:MM (FAILED: <Класс>; check the session: ops/login.sh)`, `docker compose ps` — collector `unhealthy`. Записать класс ошибки в реестр (N9). Сетевой сбой (Telegram недоступен при подключении или на пробе: `OSError`, `TimeoutError`, в том числе `ConnectionError`) выглядит иначе: `last pass HH:MM (FAILED: Telegram unreachable: <Класс>)`, без совета `ops/login.sh`; collector `unhealthy`, следующий проход переподключается сам (P5 2.1, 2.2). Если такая строка висит дольше пары проходов при живой сети сервера, сообщить.
- [ ] **P4.1.6 (N9, A22).** Первый запуск `ops/login.sh` на сервере. Скрипт печатает шаги `==> stop collector`, `==> login`, `==> start collector`, после него коллектор `healthy`. Строка `WARNING: collector did not start` до первого `ops/deploy.sh` — норма (контейнера ещё нет), после деплоя — сообщить.
- [ ] **P4.3.1 (N16).** После архивации закрытого канала-участника в `channels list` у него не должно висеть ошибки выхода, `member` = нет. Если висит ошибка не CLOSED, записать её класс в реестр (N16).

### P4 — проект claude.ai (к разделу 5)
- [ ] **P4.3.3 (A19).** Названия переключателей подтверждения инструментов в настройках коннектора claude.ai не сверены. Если шаг «Подтверждение пишущих инструментов» не совпадает с тем, что видно в настройках, сообщить.

### P4 — вопросы автору
- [x] **P4.2.4 (N19).** Исправлено в P5 6.1. SDK пишет в лог `mcp` полный traceback ошибки инструмента. В тексте psycopg (`DETAIL`) могут оказаться значения строки, в том числе текст памяти. Клиент видит только `Error executing tool …`. Решить, чинить ли в следующем задании: ловить в `calllog.logged` и логировать только имя класса.
- [ ] **P4.3.2 (N17).** При `left N: a, b, … and K more` имена K каналов не названы, а `guide.md` говорит только «ответ с `left N: …` → вызвать снова». Решить, нужна ли подсказка Claude, как получить остальные каналы. Например, повторный `memory_read` без названных каналов или правка `guide.md`.
- [ ] **P4.2.3 (N14).** Строки `tool_calls`, записанные до P4 с хэшем инвайта в аргументах, не вычищены (удалять данные план не разрешал). До первого деплоя таких строк нет. Если журнал успел накопиться, решить, чистить ли его скриптом `ops/`.

### P5 — после деплоя и запуска коллектора (к разделам 1–2)
- [ ] **P5.2.1 (N20).** Проверить вживую переподключение коллектора при первом сетевом сбое на сервере. В `status` должна появиться строка `last pass HH:MM (FAILED: Telegram unreachable: <Класс>)`, а следующий проход должен пройти сам (`ok, N new`) без перезапуска контейнера. Если коллектор остаётся `unhealthy` дольше трёх проходов при живой сети, выполнить `docker compose restart collector` и сообщить (поведение Telethon после исчерпания `connection_retries` проверено только по коду).
- [ ] **P5.2.4 (N22).** Если канал с `username` попал в CLOSED, а у строки есть и инвайт, сообщить. Неудачный поиск по `username` не переходит к инвайту.
- [ ] **P5.6.4 (A20).** Перед первым `ops/deploy.sh` один раз проверить, что caddy с коротким секретом не стартует: `docker compose --profile prod up -d caddy` при `MCP_TOKEN` короче 32 символов. Ожидается ошибка в `docker compose logs caddy` и перезапуски контейнера. С нормальными секретами caddy должен быть `running`. После смены версии образа caddy сверить, что `command:` в `docker-compose.yml` совпадает с командой образа.
- [ ] **P5.7.1 (N42).** `ops/deploy.sh` после успешного деплоя вызывает `docker image prune -f`. Эта команда чистит висячие образы всего хоста, а не только проекта. Если на сервере есть другие проекты Docker, решить, устраивает ли это.
- [ ] **P5.7.2 (N45).** Один раз пройти раздел «Восстановление на новом VPS» на тестовом сервере или проверить по шагам на текущем. Убедиться, что внешний монитор `https://mcp.<домен>/` можно настроить на ожидаемый код 404. `restore.sh` на новом сервере может закончиться `restore done; services not healthy`: в дампе старый `last_pass`, а сессии ещё нет. Это ожидаемо, дальше идёт `ops/login.sh`.
- [ ] **P5.3.1 (допущение: пустая база до деплоя).** Миграция `005_review_fixes.sql` добавляет ограничения целостности и рассчитана на базу без нарушений. Если до слияния P5 на сервер уже деплоили `main` и там накопились данные, перед `ops/deploy.sh` с P5 выполнить на сервере запрос (только чтение, хэши инвайтов не выводит): `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT (SELECT count(*) FROM posts WHERE dup_of = id) AS dup_self, (SELECT count(*) FROM dossier d JOIN posts p ON p.id = d.post_id WHERE d.channel_id <> p.channel_id) AS dossier_bad, (SELECT count(*) FROM forecasts f JOIN posts p ON p.id = f.post_id WHERE f.channel_id <> p.channel_id) AS forecasts_bad, (SELECT count(*) FROM forecasts WHERE (status = 'open') <> (closed_at IS NULL)) AS forecasts_closed, (SELECT count(*) FROM (SELECT 1 FROM dossier WHERE kind = 'note' GROUP BY topic_id, text HAVING count(*) > 1) t) AS notes_dup, (SELECT count(*) FROM (SELECT 1 FROM channels WHERE invite IS NOT NULL GROUP BY invite HAVING count(*) > 1) t) AS invite_dup"`. Ожидается шесть нулей. Если хоть одно число не 0, не деплоить и сообщить, какой столбец не 0: миграция упадёт, `mcp` не стартует. Если сервер ещё не разворачивали, шаг не нужен.

### P5 — проект claude.ai (к разделу 5)
- [ ] **P5.4.2 (N28).** При большом непрочитанном проверить, что страницы `fetch_new` идут кругами (у каждого канала есть посты на первой странице), а `left` убывает до 0. `fetch_new` без фильтра загружает всё непрочитанное в память: если на реальном объёме ответ заметно медленнее нескольких секунд, сообщить.
- [ ] **P5.4.5 (N31).** Посты моложе суток показывают `views N @Hh` вместо `xN.N`, потому что просмотры обновляются раз в `recheck_hours`. Проверить, что Claude в обзоре не выдаёт ранний замер за резонанс. Если резонанс в дневном обзоре бесполезен, сообщить.
- [ ] **P5.7.3 (N46).** Проверить сценарий «одна часть — один чат». После «дальше» Claude предлагает новый чат, а в новом чате `status` строит план заново. Продолжение части идёт через `fetch_new(cursor=…)` без повторного фильтра. `mark_read` вызывается с курсором `fetch_new` и `scope` части.
- [ ] **P5.3.7 (A24).** Планы запросов проверены тестом на 50 тыс. постов, но вживую не проверены, как и generic plans psycopg после 5 запусков. Если `search`/`fetch_new` на реальной базе станут медленными, снять `EXPLAIN (ANALYZE)` запроса и сообщить.
- [ ] **P5.4.3 (допущение: скрытие дублей по частям).** При обзоре по частям дубль, оригинал которого попал в другую часть, выводится в своей части с пометкой `repost of <ref>`. Оценка объёма частей в `status` может из-за этого разойтись с реальным объёмом. Проверять вместе с P3.2.2: если расхождение больше 10 % и в частях много `repost of`, сообщить.
- [ ] **P5.3.6 (допущение: `before_date`).** `mark_read(before_date=…)` ставит отметку на последний пост канала старше даты, считая, что `msg_id` в канале растёт вместе с датой. Один раз проверить на живых данных: попросить Claude вызвать `mark_read(before_date=<вчера>)`, затем `channel_posts` по любому каналу. Первым непрочитанным должен быть первый пост после этой даты. Если пост с более ранней датой остался непрочитанным или пост с более поздней датой оказался прочитанным, сообщить.

### P5 — вопросы автору
- [ ] **P5.В1 (N35).** `status`, `channels list` и ответ `remember` при переполнении обрезаются с пометкой `[cut, N]`, страниц у них нет. Решить: делать страницы или закрепить обрезку в Hard rule 8 и концепции.
- [ ] **P5.В2.** `PAGE_MIN = 2000` — константа кода, а не ключ `state` (проверка значения, не настройка). Оставить так или сделать ключом.
- [ ] **P5.В3 (A13).** Описание `items` в `remember` задано через `pydantic.Field`. `pydantic` уже есть в `uv.lock` как зависимость `mcp`, `pyproject.toml` не менялся. Подтвердить, что это допустимо.
- [ ] **P5.В4.** Упрощения:
  - план частей «часть = K страниц» (`parts.py`);
  - одно SQL-представление видимых строк темы вместо трёх копий;
  - удалить `state.guide` и `ops/guide.sh`;
  - отказаться от динамического скрытия дублей;
  - удалить `echo` после замеров P1 1.11.
  Решить, какие брать в следующее задание.
- [ ] **P5.В5.** Продуктовые идеи:
  - автовыбор режима в `status` (обычный день ~600 постов не влезает в 3 части `full`);
  - один инструмент `commit` вместо `remember`, `memory_rewrite` и `mark_read`;
  - не повторять текст обзора в `mark_read` (A3);
  - поле `stance` у записей;
  - чтение свёрнутых записей за период.
- [ ] **P5.В6.** HMAC-подпись курсора. Сейчас пост может подсунуть курсор для `mark_read`, ущерб ограничивает `LEAST`.
- [ ] **P5.В7.** Остатки:
  - A21: текст опросов, скрытые ссылки;
  - rate-limit тяжёлых запросов MCP;
  - срок хранения `tool_calls` и `digests` (A23, остаток).
- [ ] **P5.В8 (N3, 3.7).** Нечёткий `search` по частому слову законно идёт через Seq Scan. Путь через индекс для частых слов тестом не закреплён. Решить, приемлемо ли это.
- [ ] **P5.В9.** Мелкие решения P5, которые стоит подтвердить или отменить:
  - 4.3: `mark_read(before_date, group)` считает дубли без фильтра;
  - 4.4: оценка `status` учитывает префикс `> ` один раз на пост;
  - 5.3: пустая `version` карточки считается 0;
  - 6.2: `+слово` после пробела тоже скрывается в журнале (ложное срабатывание только в логе);
  - 7.2: шаг «Копия `.env`» просит выполнить `cat .env` в своём терминале;
  - 7.3: раздел `digest` в `guide.md` вырос до ~1 870 слов (ориентир ≤ ~1 700).

### P6 — после деплоя (к разделу 2)
- [ ] **P6.2.3 (rich-посты).** После `ops/deploy.sh` с P6 один раз догрузить посты, которые коллектор пропускал с июля 2026: `ops/refetch.sh <число дней с 1 июля 2026 по сегодня>`. Скрипт печатает по каналу `rewound <канал>: <старый> -> <новый>, read up to <отметка>` и итог `N channels rewound`. Посты ниже отметки «прочитано» вернутся прочитанными: в `fetch_new` их не будет, их видно через `search` / `channel_posts`. Дождаться прохода коллектора (на большом окне — нескольких проходов), затем вызвать `status`. В `last pass … (ok, N new)` должно быть заметное `N`, в `errors` — ни одной новой ошибки. Если в логе коллектора есть строки `blank message … dropped; fields: …`, переписать имена полей и сообщить.
- [ ] **P6.2.4 (СТОП, деплой).** После слияния `task/P6-rich-messages` в `main`: `ops/deploy.sh`, затем шаг P6.2.3 выше. После прохода коллектора в чате вызвать `status` и `search` по слову из rich-поста (пост нового формата Telegram: заголовки, списки, таблицы) — пост должен найтись с плоским текстом. `docker compose logs collector | grep "blank message"` не должен показывать rich-посты (в списке полей нет `rich_message`). Код P6 до этого шага проверен только на фейках.

### P7 — перед деплоем (к разделу 1)
- [ ] **P7.2.1 (миграция 006).** Миграция `006_dossier_text_dedup.sql` заменяет уникальный индекс досье на `dossier_ref_text_uq` (канал, тема, пост, `md5(text)`) — без `kind`. Если на сервере в одной теме по одному посту уже есть строки `entry` и `shift` с одинаковым текстом, миграция упадёт и откатится, `mcp` не стартует. Перед `ops/deploy.sh` с P7 выполнить на сервере (только чтение):
  ```
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT channel_id, topic_id, post_id, count(*) FROM dossier WHERE post_id IS NOT NULL GROUP BY channel_id, topic_id, post_id, md5(text) HAVING count(*) > 1"
  ```
  Ожидается `(0 rows)` — деплоить. Есть строки — не деплоить: посмотреть их (`SELECT id, kind, date, text FROM dossier WHERE channel_id = <channel_id> AND topic_id = <topic_id> AND post_id = <post_id>`; у `_global` `channel_id` пустой — тогда `channel_id IS NULL`), решить, какую из одинаковых строк удалить, удалить её вручную (`DELETE FROM dossier WHERE id = <id>`) и повторить проверку.

### P7 — после деплоя (к разделам 1–2)
- [ ] **P7.6.4 (правила).** Правка правил через `ops/guide.sh set` перекрывает новый `app/mcp/guide.md` (лимиты, `refs_only`, `gaps`, `[photo]`). Проверка на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT key, length(value::text) FROM state WHERE key = 'guide'"`. Строка есть — сохранить свою правку (`ops/guide.sh show > ~/guide-old.md`, прислать Claude, если её надо перенести в `guide.md`), затем `ops/guide.sh clear`. Проверка: `ops/guide.sh show | grep -c refs_only` — не `0`.
- [ ] **P7.1.1 (лимиты в `state`).** Новые умолчания — карточка 4500, досье канала 100 000, предупреждение с 90 000 — не действуют, если в таблице `state` есть свои строки этих ключей. Проверка: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT key, value FROM state WHERE key IN ('card_max','dossier_channel_max','dossier_warn')"`. Ожидается `(0 rows)`. Есть строки и они не заданы вами намеренно — удалить вручную: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "DELETE FROM state WHERE key IN ('card_max','dossier_channel_max','dossier_warn')"`. Действует со следующего вызова, без перезапуска. Проверка: в чате `status` — строка `memory:` показывает `dossier X/100 000`.
- [ ] **P7.5.1 (пометки `[photo]`, по желанию).** Rich-посты, собранные до P7, остаются без строк `[photo]` / `[video]` / … на месте картинок. Чтобы пометки появились в постах последних 30 дней: `ops/refetch.sh 30` (вывод и прочитанность — как в шаге P6.2.3). `ops/refetch.sh` обновляет только текст; `is_ad` и `dup_of` у этих постов не пересчитываются.
- [ ] **P7.5.1 (ложные «edited», к сведению).** Первая перепроверка коллектора после деплоя (`recheck_hours`, окно `recheck_days`, сейчас 3 дня) увидит у rich-постов с картинками новый текст с пометками и поставит им `edited_at` — в выдаче у них появится `edited`, хотя автор канала пост не правил, — и заново посчитает `is_ad`. Ничего не ломается; решить, нужно ли это чинить (отдельное задание).

### P7 — живая проверка (СТОП 6.5, к разделу 5)
- [ ] **P7.6.5 (пропуски spydell_finance).** На сервере `docker compose logs collector | grep "blank message"` — есть ли пустые сообщения spydell_finance. Нет — разбор плана подтверждён: пропуски id — реклама, удалённая автором канала до загрузки истории. Есть — переписать строки (без текста постов) и сообщить.
- [ ] **P7.6.5 (claude.ai).** В новом чате проекта:
  - `status` — в строке `memory:` `dossier X/100 000`, после `errors:` строка `gaps 7d: …` (или `gaps 7d: none`);
  - «тг: покажи ссылки досье spydell_finance» → `memory_read(channels=["spydell_finance"], refs_only=true)` — блок `# spydell_finance · refs · N refs in K topics` с номерами постов по темам;
  - вторая запись с другим текстом по тому же посту в той же теме (`remember`) → `entry saved`; тот же текст ещё раз → `entry already saved`; третья запись по этому посту в теме → `ERROR ref_limit: …`.
  Сообщить Claude, что не совпало.

### P8 — после деплоя (к разделу 2)
- [ ] **P8 (отметки в Telegram).** Миграция `007_tg_read_marks.sql` применится сама при старте `mcp`. После первого прохода коллектора все каналы, где аккаунт состоит, станут в Telegram прочитанными до отметки базы. Проверка: в чате прочитать обзор и вызвать `mark_read`; через ≤ 20 минут (`poll_minutes`) в приложении Telegram у этих каналов не должно остаться непрочитанного до последнего поста обзора. В `status` строка `errors` не должна показывать ошибок отметок по каналам. Если каналы в Telegram остались непрочитанными без ошибок — сообщить (Telegram не принял `ReadHistoryRequest`).

### P9 — публикация (до слияния `task/P9-license`)
- [ ] **P9.4.2 (разбор находок).** Прочитать в `docs/audit/licenses.md` раздел «Перед публикацией» (значения там только маской). Секретов ни в текущих файлах, ни в истории не найдено; найдены личные пометки, решение по каждой — ваше:
  - URL вашего аккаунта GitHub в `README.md`, ссылка на артефакт claude.ai в разделе «Источники» концепции, подпись `@имя` в строке «дата · автор» концепции и ревью — оставить или убрать отдельной правкой (уже есть в `origin/main`, из истории правка их не уберёт);
  - личная почта в метаданных почти всех коммитов, в том числе опубликованных в `origin/main`. Оставить или на GitHub в «Settings → Emails» включить «Keep my email addresses private» и «Block command line pushes that expose my email», а локально для будущих коммитов `git config user.email "<ваш noreply-адрес с этой страницы>"`. Сменить почту в прошлых коммитах можно только переписыванием истории: меняются все хэши, нужен force push — только осознанно, отдельным решением.
- [ ] **P9.4.2 (свои значения).** Проверка искала по шаблонам и ваших конкретных значений не знала. В своём терминале (не в чате Claude) по одному проверить домен сервера, IP сервера, свой Telegram ID и имена закрытых каналов: `git log -p --all | grep -c "<значение>"`. Ожидается `0`. Сами значения никуда не вставлять: ни в файлы, ни в чат, ни в коммиты. Не `0` — уточнить, опубликовано ли: `git log -p origin/main | grep -c "<значение>"`.
- [ ] **P9.4.2 (если нашлось в `origin/main`).** Если это секрет доступа к MCP — сразу сменить на сервере: `ops/rotate-secret.sh path` (`MCP_PATH_SECRET`) или `ops/rotate-secret.sh token` (`MCP_TOKEN`); скрипт меняет только эти два секрета и печатает новый адрес или заголовок для коннектора claude.ai. Остальное (домен, IP, Telegram ID, имена каналов) скрипт не меняет. Решить, переписывать ли историю (все хэши меняются, force push) или оставить: опубликованное уже могли скопировать. Находка только в локальных ветках — не пушить эти ветки.
- [ ] **P9.4.2 (слияние и пуш).** После шагов выше слить `task/P9-license` в `main` и запушить только `main` (`git push origin main`). Локальные ветки `backup/*` (и прочие `task/*`) не пушить: в них 181 коммит, которых нет в `origin/main` (`docs/audit/licenses.md`, «История git»). Не использовать `git push --all` и `git push --mirror`.
- [ ] **P9.4.2 (GitHub).** После пуша на странице репозитория проверить, что в блоке About показана лицензия MIT (GitHub берёт её из `LICENSE`). В настройках репозитория (раздел безопасности кода) включить Secret scanning и Push protection.
