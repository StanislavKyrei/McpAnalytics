# Чек-лист: что сделать самому

Документ для автора проекта. Шаги по порядку. Команды — для Windows (PowerShell или Git Bash) из папки `D:\Project\McpAnalytics`; Python на хосте не нужен, всё выполняется через `docker compose`. Секреты не вставляйте в чат, issues и коммиты.

Система развёрнута и работает. Разделы 1–3 — справочник: повторная настройка, новый сервер, новый канал; текущие дела — «Открытые шаги» в конце.

## 1. Сервер и первый деплой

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
- [ ] **Доступ сервера к репозиторию.** Репозиторий публичный: сервер клонирует его и делает `git fetch` по HTTPS без входа в GitHub, ключ SSH для GitHub на сервере не нужен; `ops/deploy.sh` проверяет CI через открытый API GitHub, без токена.
- [ ] **Клон.** На сервере под `deploy`: `git clone https://github.com/<аккаунт>/<репозиторий>.git /srv/tg-reader`. Ветка — `main`.
- [ ] **`.env`.** На сервере (секреты генерируются сразу в файл и на экран не выводятся):
  ```
  cd /srv/tg-reader
  cp .env.example .env
  chmod 600 .env
  sed -i "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$(openssl rand -hex 24)/; s/^MCP_PATH_SECRET=$/MCP_PATH_SECRET=$(openssl rand -hex 24)/; s/^MCP_TOKEN=$/MCP_TOKEN=$(openssl rand -hex 24)/; s/^OAUTH_KEY=$/OAUTH_KEY=$(openssl rand -base64 32 | tr '+/' '-_')/" .env
  nano .env
  ```
  В `nano` заменить `MCP_DOMAIN=mcp.example.com` на `mcp.<домен>`; `COMPOSE_PROFILES=prod` и `ALLOWED_IPS` оставить как есть; `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` — в разделе 2. Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(POSTGRES_PASSWORD|MCP_PATH_SECRET|MCP_TOKEN)=/{print $1, length($2)}' .env` → у каждого `48`; `grep -cE '^OAUTH_KEY=[A-Za-z0-9_-]{43}=$' .env` → `1` (`OAUTH_KEY` — ключ шифрования секрета TOTP для входа через OAuth; без верного ключа `ops/deploy.sh` не запустится). `OAUTH_KEY` не менять без нужды: со сменой ключа старый секрет TOTP не расшифровать — нужен `ops/oauth.sh user-reset` (шаг «Владелец OAuth»). Пустой `MCP_PATH_SECRET` открыл бы MCP по адресу `//mcp` — деплой с секретом короче 32 символов не запустится. `POSTGRES_PASSWORD` после первого деплоя в `.env` не менять: Postgres читает его только при создании тома базы, новая строка в `.env` лишь закроет `mcp` и `collector` вход в базу. Сменить пароль — только через `\password tgreader` в `psql`, затем `.env` (порядок — `docs/architecture/deploy.md`, таблица переменных, `POSTGRES_PASSWORD`).
- [ ] **Копия `.env` в менеджере паролей.** Секреты живут только в `.env` на сервере: пропал сервер — пропали и они (раздел «Восстановление на новом VPS»). На сервере `cat .env`, скопировать весь текст в защищённую заметку менеджера паролей (например, «tg-reader .env»), затем `clear`. В чат, issues и коммиты не вставлять. Копию обновлять после каждой правки `.env`: `TG_API_ID`/`TG_API_HASH`/`HEALTHCHECK_URL` (раздел 2), `ALLOWED_IPS`, `OAUTH_KEY`, `ops/rotate-secret.sh`. Без копии `OAUTH_KEY` на новом сервере вход через OAuth придётся настроить заново (`ops/oauth.sh user-reset`): в дампе секрет TOTP зашифрован этим ключом, самого ключа в дампе нет.
- [ ] **Деплой.** На сервере: `cd /srv/tg-reader && ops/deploy.sh` (если «Permission denied» — `bash ops/deploy.sh`), затем `docker compose ps` — `postgres`, `mcp` в состоянии `healthy`, `caddy` — `running`. Здесь и дальше запускать и обновлять сервисы через `ops/deploy.sh`: он проверяет длину трёх секретов и формат `OAUTH_KEY` до дампа и сборки (`ERROR: OAUTH_KEY in .env is missing or not a Fernet key …` — ключа нет или он испорчен: задать по шагу «`.env`» и запустить снова). Caddy и сам не стартует, если `MCP_PATH_SECRET` или `MCP_TOKEN` короче 32 символов (A20): он перезапускается по кругу, MCP закрыт, в `docker compose logs caddy` строка `caddy: <ИМЯ> is shorter than 32 characters; …`. Поэтому ручной `docker compose up -d caddy` из шагов ниже безопасен; после него `docker compose ps` — `caddy` `running`, а не `restarting`. `POSTGRES_PASSWORD` проверяет только `ops/deploy.sh`.
- [ ] **Проверка снаружи.** С ПК: `curl -s -o /dev/null -w "%{http_code}" https://mcp.<домен>/` → `404` (сертификат получен, без секрета доступа нет; в PowerShell писать `curl.exe`).
- [ ] **Внешний монитор MCP (A23).** Изнутри сервера MCP проверяет только Docker; о недоступности снаружи никто не сообщит. В любом бесплатном сервисе HTTP-мониторинга (например, UptimeRobot или Better Stack): монитор HTTP(S) на `https://mcp.<домен>/` (без секрета в адресе: монитор — посторонний сервис), интервал 5 минут, ответ «доступен» — код `404` (именно его отдаёт Caddy без секрета; если сервис не позволяет задать ожидаемый код, выбрать другой), уведомление о сроке SSL-сертификата — за 7 дней (Caddy продлевает его сам задолго до срока; письмо значит, что продление не идёт: `docker compose logs --since 24h caddy`), уведомления — на почту. Монитор видит падение VPS, Caddy и сертификата, но не `mcp` за Caddy (на `/` Caddy отвечает `404` и без `mcp`): `mcp` проверяет Docker (`docker compose ps` → `healthy`), коллектор — пинг `HEALTHCHECK_URL` (раздел 2).
- [ ] **Часы сервера.** Код TOTP живёт 30 секунд: при уходе часов вход не пройдёт. На сервере `timedatectl` → `System clock synchronized: yes` и `NTP service: active`. Иначе `sudo timedatectl set-ntp true`, через минуту проверить снова; не помогло — сообщить Claude.
- [ ] **Владелец OAuth.** Нужно приложение-аутентификатор на телефоне (Google Authenticator, Aegis, 2FAS, менеджер паролей с TOTP). Придумать логин (латиница, цифры, `_ . -`, до 64 знаков) и пароль от 16 символов, сохранить их в менеджере паролей. На сервере: `ops/oauth.sh user-create <логин>` → `Password (16+ chars):` и `Repeat:` — пароль дважды (на экране не виден). Итог: `OK: user <логин> created for reader 1`, строка `otpauth://totp/tg-reader:<логин>?secret=…` и `secret (base32): …` — показываются один раз. В аутентификаторе: добавить вручную (ввести ключ), имя `tg-reader`, ключ — значение после `secret (base32):`, тип — по времени (TOTP); затем `clear`. В чат, issues и коммиты эти строки не вставлять. Проверка: аутентификатор показывает 6 цифр, меняются раз в 30 секунд. `ERROR: OAUTH_KEY missing or invalid …` — ключа нет в `.env` (шаг «`.env`»), после правки `ops/deploy.sh`; `ERROR: reader 1 or this login has a user already. Use user-reset` — владелец уже есть: новый пароль и TOTP — `ops/oauth.sh user-reset` (телефон потерян — так же; старые токены при этом живут, после утечки — раздел «Утечка доступа»).
- [ ] **Подключение коннектора claude.ai (OAuth).** Окно входа закрыто всегда, кроме минут подключения: страницы входа отвечают `404`. На сервере `ops/oauth.sh open` → `OK: login window open for 10 min, until <время> (Asia/Tbilisi); …` (другое число минут — `ops/oauth.sh open 20`, не больше 60). Затем claude.ai → Settings → Connectors → Add custom connector: имя `tg-reader`, адрес `https://mcp.<домен>/mcp`, без заголовков и без Client ID → Add → Connect. Откроется страница «Вход в tg-reader» на `mcp.<домен>`: логин, пароль, «Код из приложения» — 6 цифр из аутентификатора → «Войти». Страница «Подключение коннектора»: клиент `Claude`, «Зарегистрирован … назад» и «Запрос создан … назад» — секунды или минуты (часы — это чужая ссылка: «Отмена»); галочки `tg:read` и `tg:write` включены, `tg:delete` (архив каналов и сброс групп из чата) — по желанию → «Разрешить». Браузер вернётся в claude.ai, коннектор подключён, окно входа закрылось само. Проверка: новый чат, «тг: сколько непрочитанного?» → ответ `status`; на сервере `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok, client_id, subject FROM tool_calls ORDER BY at DESC LIMIT 5"` → `subject` = `1`. Если что-то не так:
  - «Вход не удался» — неверные логин, пароль или код, либо код уже использован: вернуться назад, подождать новый код, ввести снова. Несколько неудач подряд — растёт пауза перед следующей попыткой: `ops/oauth.sh unlock`, затем снова.
  - Страница `Not Found` (`404`) — окно закрыто или прошло 5 минут с начала входа: `ops/oauth.sh open`, затем в claude.ai снова Connect.
  - claude.ai сразу пишет об ошибке подключения, страница входа не открылась: окно входа закрыто — `ops/oauth.sh open` и снова Connect. Окно открыто — на сервере `ops/oauth.sh events` → в конце блок `Refused registrations:` — строка `auth_method=…` значит, что claude.ai не принят как публичный клиент (N51): сообщить Claude эту строку. Пусто — проверить IP-фильтр шагом (а).
  - Без OAuth (до P14, N52) работает и старый способ — адрес с секретом `https://mcp.<домен>/<MCP_PATH_SECRET>/mcp` или `/mcp` с заголовком, шаг (в); его выключает `ops/oauth.sh legacy off` (раздел «Открытые шаги», P13.8.3).
  Общие проверки:
  - (а) **Кому отказано.** На сервере в `/srv/tg-reader`:
    ```
    docker compose logs --no-log-prefix --since 1h caddy | grep '"status":404' | grep -o '"remote_ip":"[^"]*"' | sort | uniq -c
    ```
    Лог Caddy — JSON без пути запроса и без `Authorization`; команда выводит только IP и число отказов. IP вида `172.x` или `10.x` — Docker подменил адрес клиента: фильтр так работать не будет, сообщить Claude.
  - (б) **Коннектор не подключается, а в логе 404 с IP вне `160.79.104.0/21 153.61.208.0/20`** (бывало, что коннекторы ходили не с опубликованных адресов): в `nano .env` временно `ALLOWED_IPS=0.0.0.0/0` (токен OAuth и секрет всё равно защищают), `docker compose up -d caddy`, вызвать `status` из чата, найти IP чата командой (а) без `grep '"status":404'`; затем вернуть в `.env` фильтр с нужным диапазоном (опубликованные плюс найденный) и снова `docker compose up -d caddy`. Найденный диапазон сообщить Claude.
  - (в) **Старый способ (до P14): «Request headers»** в диалоге «Add custom connector» — бета, видна не всем. Значение: `Bearer <token>` (слово `Bearer`, пробел, токен из `MCP_TOKEN`). Раздела нет — подключать по адресу с секретом в пути `https://mcp.<домен>/<MCP_PATH_SECRET>/mcp`.
  - (г) **Следует ли чат `instructions` сервера** (от этого зависит шаг «Скил `tg-digest`» раздела 3). Новый чат вне проектов, запрос «тг: сколько непрочитанного?» → Claude первым вызывает `guide`, затем `status`. Проверка на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok FROM tool_calls ORDER BY at DESC LIMIT 10"` → у самого раннего вызова этого чата `tool` = `guide`.

## 2. Запуск коллектора

Система уже развёрнута в разделе 1: `collector` запущен, но без `TG_API_ID`/`TG_API_HASH` и сессии в Telegram не ходит — ждёт. Одна сессия аккаунта-коллектора — одна система: две сессии одновременно нельзя. Команды «на сервере» — под `deploy` в папке проекта: `ssh deploy@<ip>`, затем `cd /srv/tg-reader`. Запросы `psql` ниже только читают базу, если не сказано иное. Время в базе и логах — UTC (Тбилиси = UTC+4).

- [ ] **Подготовить заранее.**
  - `api_id` и `api_hash`: my.telegram.org → войти номером аккаунта-коллектора → API development tools → (если приложения нет: заполнить App title и Short name, Create application) → поля `App api_id` и `App api_hash`. Хранить только в `.env` на сервере.
  - SIM-карта аккаунта активна (придёт код), пароль 2FA известен.
  - Файл `channels.csv` в папке проекта на ПК (он в `.gitignore`), по образцу `ops/channels.example.csv`: первая строка `target,groups,side`, дальше по строке на канал. `target` — `@username`, `t.me/username` или инвайт `https://t.me/+…`; `groups` — группы через `;`; `side` — сторона (`ru_state`, `ru_opposition`, `ua`, `us`, `eu`, `cn`, …) или пусто. Редактировать в Блокноте или VS Code, кодировка UTF-8, разделитель — запятая (Excel с русской локалью сохраняет CSV через `;` — так не подойдёт).
- [ ] **`TG_API_ID`/`TG_API_HASH` в `.env`.** На сервере: `nano .env`, дописать значения в строки `TG_API_ID=` и `TG_API_HASH=` (без кавычек и пробелов). Обязательно и `HEALTHCHECK_URL=` — адрес пинга «сбор жив» (коллектор шлёт его после каждого удачного прохода; без него остановку сбора замечаете только вы в чате): healthchecks.io → Add Check → Period 30 minutes, Grace 30 minutes → скопировать ping URL; письмо придёт, если проходы прекратятся или падают (мёртвая сессия, Telegram недоступен). Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(TG_API_ID|TG_API_HASH|HEALTHCHECK_URL)=/{print $1, length($2)}' .env` → у `TG_API_ID` и `HEALTHCHECK_URL` не `0`, у `TG_API_HASH` — `32`. Обновить копию `.env` в менеджере паролей (раздел 1).
- [ ] **Повторный деплой.** На сервере: `ops/deploy.sh` — система уже работает, скрипт проверит CI на `main`, сделает дамп, обновит код (`git merge --ff-only`) и пересоздаст `collector` с новыми переменными. В конце `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`. `docker compose logs --tail 5 collector` → строка `TG_API_ID, TG_API_HASH or the session file is missing; waiting.` — сессии ещё нет, так и должно быть.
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

## 3. Проект claude.ai, стартовые карточки, неделя чтения

Система развёрнута в разделе 1, коллектор работает с раздела 2. Команды «на сервере» — под `deploy` в папке проекта: `ssh deploy@<ip>`, затем `cd /srv/tg-reader`. Запросы `psql` ниже только читают базу. Время в базе — UTC (Тбилиси = UTC+4).

- [ ] **Обновить сервер, если код менялся.** На сервере `git fetch -q && git status -sb | head -n 1` → есть `[behind N]` — запустить `ops/deploy.sh`, затем `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`, `caddy` — `running`. Без `[behind …]` ничего не делать.
- [ ] **Проект «Telegram».** claude.ai → Projects → Create project → имя `Telegram` → создать. В проекте: Instructions (инструкции проекта) → вставить содержимое `skill/project-instructions.md` целиком (4 строки) → сохранить. Проверка: новый чат в проекте, «тг: сколько непрочитанного?» → коннектор tg-reader включён (меню инструментов под полем ввода), Claude первым вызывает `guide`, затем `status`; на сервере `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok FROM tool_calls ORDER BY at DESC LIMIT 10"` → у самого раннего вызова этого чата `tool` = `guide`.
- [ ] **Подтверждение пишущих инструментов (A19).** claude.ai → Settings → Connectors → tg-reader → разрешения инструментов: для `channels`, `mark_read`, `remember`, `memory_rewrite` выбрать «Needs approval» («спрашивать каждый раз», не «Always allow»; точные названия пунктов могут отличаться), остальные можно оставить разрешёнными. Настройка — у каждого коннектора своя: после удаления и нового добавления коннектора выставить снова. Галочки `tg:read`/`tg:write`/`tg:delete` при входе её не заменяют: claude.ai просит все права сразу (N49). Иначе текст поста может заставить чат добавить или архивировать канал (коллектор вступит или выйдет личным аккаунтом), записать мусор в память или отметить непрочитанное прочитанным. Проверка: в новом чате проекта «тг: отметь всё прочитанным» → чат спрашивает разрешение перед `mark_read` — отказать. Если раздела разрешений нет, сообщить Claude.
- [ ] **Скил `tg-digest` — только если при подключении коннектора (раздел 1, шаг (г)) чат вне проекта не вызвал `guide` сам.** Вызвал — шаг пропустить: скил нужен только для чатов вне проекта. На ПК в PowerShell из папки проекта:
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
- [ ] **Прислать Claude:** число готовых карточек и замечания к `guide`.
- [ ] **Неделя чтения.** Обзор — в проекте, каждый раз в новом чате: «тг: что нового» (или «тг: что нового по Китаю»). По ходу отмечать:
  - укладывается ли обзор в лимит пятичасового окна Pro: claude.ai → Settings → Usage, процент окна до и после обзора; упирается в лимит — попросить «тг: что нового, кратко» (режим `brief`) и сравнить;
  - что в обзорах не так (формат, выбор главного, ссылки, записи в память).
  - Правила можно поправить без деплоя: на сервере `ops/guide.sh show > ~/guide.md`, `nano ~/guide.md`, `ops/guide.sh set ~/guide.md` (действует с нового чата); вернуть правила из репозитория — `ops/guide.sh clear`. Такая правка перекрывает `app/mcp/guide.md` и после деплоя: прислать её Claude, а после деплоя с обновлённым `guide.md` выполнить `ops/guide.sh clear`.
  - Неудачная карточка: `ops/memory.sh card-history @x` → `ops/memory.sh card-restore @x <версия>`. Неудачное сжатие темы: `ops/memory.sh summary-revoke <id>`; номер сводки — в строке `summary #<id> (to …)` темы: в чате попросить «покажи тему <тема> канала @x» (`memory_read(topics=[…])`) или посмотреть в выгрузке `ops/memory.sh export`. Запасной способ — запрос на сервере:
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT d.id, CASE WHEN d.channel_id IS NULL THEN '_global' ELSE COALESCE(c.username, '#' || c.id) END AS channel, t.title AS topic, d.covers_until, d.created_at, d.revoked_at FROM dossier d JOIN topics t ON t.id = d.topic_id LEFT JOIN channels c ON c.id = d.channel_id WHERE d.kind = 'summary' ORDER BY d.id DESC LIMIT 20"
    ```
    `id` — номер для `summary-revoke`; `revoked_at` не пусто — сводка уже отменена; `created_at` — UTC.
- [ ] **В конце недели — прислать Claude** выводы команд ниже (на сервере), без `.env` и секретов:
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

  - реклама за неделю — отметить посты, которые на деле не реклама (полный текст — запросом из раздела 2, шаг «Через сутки»):
    ```
    docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT COALESCE(c.username, c.title, '#' || c.id) || '/' || p.msg_id AS ref, left(regexp_replace(p.text, '\s+', ' ', 'g'), 80) AS text FROM posts p JOIN channels c ON c.id = p.channel_id WHERE p.is_ad AND p.date > now() - interval '7 days' ORDER BY p.date DESC LIMIT 50"
    ```
  - ложные склейки: блок пар из раздела 2 («Через сутки: подбор `dup_similarity`») с `\set days 7` вместо `\set days 1`; строки с `merged` = `t`, где посты на деле разные;
  - укладывался ли обзор в лимит Pro и в каком режиме (`full` или `brief`); замечания к обзорам.

## Регулярно

- [ ] **Выпуск изменений.** Ветка задачи — только через PR: с ПК `git push -u origin <ветка>`, на GitHub открыть PR в `main` → дождаться трёх зелёных проверок `static`, `test`, `smoke` (красная — прислать Claude лог упавшего шага) → merge → дождаться зелёного `ci` на `main` (вкладка Actions) → на сервере `ops/deploy.sh` → строка `CI green: <sha>`, затем `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`, `caddy` — `running`. `ERROR: CI of <sha> is not green (yet)` — CI на `main` ещё идёт или упал: подождать или разобраться, затем повторить. GitHub недоступен (`cannot reach the GitHub API`), а выпуск срочный — `ops/deploy.sh --no-ci-check` (строка `WARNING: --no-ci-check …`).
- [ ] Раз в неделю скачивать дамп базы на ПК: в WSL `cd /mnt/d/Project/McpAnalytics && ops/pull-backup.sh deploy@<ip>` (как в разделе 2). `status` в чате напомнит, если прошло больше 7 дней.
- [ ] Письмо healthchecks.io (сбор встал): на сервере `docker compose ps collector` и `docker compose logs --since 1h collector`, в чате `status` — первая строка `last pass …` скажет причину (`check the session: ops/login.sh` — войти заново, раздел 2; `Telegram unreachable` — сеть, проход повторится сам). Письмо внешнего монитора (раздел 1): `ssh deploy@<ip>` не входит — VPS недоступен, писать провайдеру; входит — `docker compose ps` и `docker compose logs --since 1h caddy`.
- [ ] После любой правки `.env` — обновить его копию в менеджере паролей (раздел 1, «Копия `.env`»).
- [ ] **claude.ai просит переподключить tg-reader** (вход OAuth истёк: 30 дней без чатов с tg-reader или `ops/oauth.sh revoke-all`) или чат получает `ERROR insufficient_scope: … needs tg:delete …` (при входе не отмечена галочка): на сервере `ops/oauth.sh open`, затем claude.ai → Settings → Connectors → tg-reader → Connect (или Disconnect и снова Connect) и вход, как в разделе 1 «Подключение коннектора claude.ai (OAuth)», с нужной галочкой. Без открытого окна вход не пройдёт.
- [ ] **Журнал входов.** Раз в месяц или при сомнениях: `ops/oauth.sh events` — входы (`login ok` / `FAIL` с IP), `Failures in 24 h`, ключи с неудачами (`Login failures since the last success`), отказанные регистрации; `ops/oauth.sh clients` — клиенты и их живые токены; `ops/oauth.sh tokens` — токены (только начало хэша; `subject 1` — ваш вход). Неудачи входа, которых вы не делали, — сообщить Claude (`ops/oauth.sh unlock` снимает паузы, если они мешают вам войти); чужой вход (`login ok` не в ваше время) — раздел «Утечка доступа».

## Утечка доступа

Если пароль, телефон с аутентификатором, `.env` или токены могли попасть к чужим (или в `ops/oauth.sh events` чужой `login ok`). На сервере под `deploy` в `/srv/tg-reader`, по порядку:

- [ ] `ops/oauth.sh close` → `OK: login window closed`.
- [ ] `ops/oauth.sh revoke-all` → `OK: N tokens revoked, unused codes burnt, pending logins ended`: коннектор claude.ai отключится.
- [ ] `ops/oauth.sh user-reset` → новый пароль дважды, затем новый секрет TOTP один раз (`secret (base32): …`): в аутентификаторе удалить старую запись `tg-reader`, добавить новую, `clear`; пароль — в менеджер паролей.
- [ ] `ops/rotate-secret.sh path` и `ops/rotate-secret.sh token` — новые секреты старого способа (выводятся один раз; `clear`); обновить копию `.env` в менеджере паролей.
- [ ] Разобрать, что было сделано: `ops/oauth.sh events`, `ops/oauth.sh clients`, вызовы инструментов по входам — `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok, client_id, subject FROM tool_calls WHERE at > now() - interval '7 days' AND subject IS DISTINCT FROM '1' ORDER BY at DESC LIMIT 50"` (вызовы не вашего входа; `legacy` — старый способ). Пишущие вызовы чужих (`mark_read`, `remember`, `memory_rewrite`, `channels`) прислать Claude: память откатывается `ops/memory.sh card-restore` / `summary-revoke` (раздел 3).
- [ ] Подключить коннектор заново: `ops/oauth.sh open` и вход (раздел 1, «Подключение коннектора claude.ai (OAuth)»).

## Восстановление на новом VPS

Если прежний сервер пропал (провайдер, диск, доступ). Нужны: копия `.env` из менеджера паролей, последний дамп на ПК (`~/tg-reader-backups` в WSL, раздел 2 «Дамп на ПК»), домен, ключ SSH на ПК. Если сервер жив, а сломана только база, — шаг «Восстановить базу» ниже на нём же, без остальных шагов.

**Что теряется:** всё записанное после скачанного дампа — память (карточки, досье, прогнозы), обзоры, отметки «прочитано» (уже прочитанное снова станет непрочитанным; в чате — `mark_read` с `before_date`), каналы, добавленные после дампа (добавить снова), правки `state` и `ops/guide.sh set` после дампа, журнал `tool_calls`; вход claude.ai через OAuth (восстановление отзывает все токены — коннектор подключить заново), смена пароля и TOTP (`ops/oauth.sh user-reset`) и `ops/oauth.sh legacy` после дампа; дампы на старом сервере, логи, сессия Telegram (файл в томе, в дамп не входит), сертификат (Caddy получит новый сам). **Не теряется:** всё, что в дампе (каналы и группы, посты, память, отметки, `state`); посты, вышедшие после дампа, коллектор догрузит сам — каждый канал продолжает с последнего собранного номера (кроме удалённых в канале).

- [ ] **Сервер.** Новый VPS и шаги раздела 1 от «A-запись» до «Клон» включительно: A-запись `mcp.<домен>` перевести на новый `<ip>`. Старая строка сервера в `~/.ssh/known_hosts` ПК мешает входу по тому же IP — `ssh-keygen -R <ip>`.
- [ ] **`.env` из менеджера паролей.** На сервере: `cd /srv/tg-reader && nano .env`, вставить сохранённый текст целиком, сохранить, `chmod 600 .env`. Проверки — командами `awk` из разделов 1 («`.env`») и 2 («`TG_API_ID`/`TG_API_HASH` в `.env`»). `POSTGRES_PASSWORD` можно оставить прежний: база создаётся заново и примет его. Копии нет — создать `.env` заново по разделу 1 и 2 (новые секреты: в claude.ai удалить коннектор и добавить снова по новому адресу или токену; новый `HEALTHCHECK_URL` или прежний из healthchecks.io; с новым `OAUTH_KEY` секрет TOTP из дампа не расшифровать — после шага «Восстановить базу» выполнить `ops/oauth.sh user-reset`, как в разделе 1 «Владелец OAuth»).
- [ ] **Деплой.** `ops/deploy.sh` (первый деплой: без дампа), `docker compose ps` — `postgres`, `mcp`, `collector` `healthy`, `caddy` `running`. С ПК — проверка снаружи (`404`, раздел 1). База пока пустая, коллектор ждёт сессию.
- [ ] **Восстановить базу.** В WSL на ПК: `ls -t ~/tg-reader-backups | head -n 3`, затем `scp ~/tg-reader-backups/<файл>.dump deploy@<ip>:~/`. На сервере: `ops/restore.sh ~/<файл>.dump tgreader`, на вопрос ввести `tgreader`. Скрипт останавливает `collector` и `mcp`, восстанавливает базу одной транзакцией, запускает их снова (`mcp` применит новые миграции), выполняет `==> OAuth after-restore` и выводит число каналов и постов. Вывод after-restore: `OK: N tokens revoked, …` и `OK: login window closed` — токены и окно входа из дампа отменены (коннектор claude.ai подключить заново, шаг «Хвосты»); `Legacy secrets: …` — старый способ доступа по состоянию дампа: если после дампа вы его выключали или меняли дату, повторить `ops/oauth.sh legacy off` или `ops/oauth.sh legacy until <ГГГГ-ММ-ДД>`; `Last user reset: <время>` — последняя смена пароля и TOTP в дампе: если меняли позже (`user-reset` после дампа), в базе старые пароль и TOTP — выполнить `ops/oauth.sh user-reset`. `ERROR: restore done; after-restore failed: run ops/oauth.sh after-restore` — выполнить `ops/oauth.sh after-restore` и разобрать вывод так же. `ERROR: pg_restore failed; tgreader is unchanged` — база не тронута: сообщить Claude текст ошибки. `ERROR: restore done; services not healthy` (через 3 минуты ожидания) здесь ожидаемо, если `docker compose ps` показывает `unhealthy` или `starting` только у `collector`: база восстановлена, но в ней время последнего прохода из дампа, а сессии ещё нет — коллектор станет `healthy` после входа и первого прохода (следующий шаг). В этом случае after-restore не выполнен: сразу `ops/oauth.sh after-restore` и разобрать вывод, как выше. Число каналов и постов тогда — запросами `count(*)` из раздела 2 («Проверка восстановления») и `SELECT count(*) FROM channels`. Затем `rm ~/<файл>.dump`.
- [ ] **Вход в Telegram.** В Telegram аккаунта-коллектора: Настройки → Устройства → завершить сеанс старого сервера (его файл сессии остался на потерянном диске). Затем на сервере `ops/login.sh` (как в разделе 2, «Вход в Telegram»). Через несколько минут `docker compose logs --since 10m collector` → `pass done: …` (первый проход дольше обычного: догружает посты после дампа), `docker compose ps collector` → `healthy` (до 5 минут после `pass done`).
- [ ] **Если вошли другим аккаунтом** (прежний недоступен): каналы в базе хранят ключ доступа (`access_hash`) прежнего аккаунта, у нового он другой, и на первом проходе каналы уходят в `error` с текстом `канал закрыт для аккаунта`. В чате `channels(action="list")`, затем для каждого такого канала — «тг: верни канал @x» (`resume`): канал встанет в очередь, коллектор найдёт его заново по username (не больше 5 поисков за проход) или по сохранённому инвайту и вступит новым аккаунтом (не больше 15 в сутки: ~30 каналов — 2–3 дня), затем догрузит посты с последнего собранного номера; отметки «прочитано» и память останутся. Текст `дубль канала #N` — этот канал уже есть в базе строкой `#N`: строку с этой ошибкой архивировать (`channels(action="archive")`), строка `#N` остаётся. Канал без username и без инвайта новый аккаунт не найдёт — после `resume` он снова `канал закрыт для аккаунта`: сообщить Claude (новый инвайт через `channels add` даст вторую строку того же канала и ошибку `дубль канала #N`).
- [ ] **Хвосты.** Ночной бэкап — строка `crontab` из раздела 2 (на новом сервере её нет); `ops/backup.sh` — первый дамп сразу; в WSL `ops/pull-backup.sh deploy@<ip>`. Коннектор OAuth: after-restore отозвал его токены — `ops/oauth.sh open` и Connect (раздел 1, «Подключение коннектора claude.ai (OAuth)»); старый способ (адрес с секретом, заголовок) при прежних домене и секретах работает без изменений, пока `Legacy secrets: accepted`. Проверка: в новом чате `status` — первая строка без `FAILED`. Внешний монитор и healthchecks.io менять не нужно, если домен и `HEALTHCHECK_URL` прежние.

## Открытые шаги

Ручные шаги, которые ещё не отмечены сделанными. `/auto` дописывает сюда шаги, оставшиеся после плана; ID в скобках — строка реестра `docs/audit/known-issues.md` (если её там нет — исправлено). Сделанное отмечать `[x]` или удалять.

### Разовые шаги после деплоя (если ещё не сделано)
- [ ] **P13.8.1 Выпуск OAuth (P13).** PR ветки `task/P13-oauth` в `main` с зелёными `static`, `test`, `smoke` → merge → зелёный `ci` на `main` (раздел «Регулярно», «Выпуск изменений»). До деплоя — ключ в `.env`, иначе `ops/deploy.sh` откажет (`ERROR: OAUTH_KEY in .env is missing or not a Fernet key …`). На сервере в `/srv/tg-reader`:
  ```
  grep -q '^OAUTH_KEY=' .env || echo 'OAUTH_KEY=' >> .env
  sed -i "s/^OAUTH_KEY=$/OAUTH_KEY=$(openssl rand -base64 32 | tr '+/' '-_')/" .env
  grep -cE '^OAUTH_KEY=[A-Za-z0-9_-]{43}=$' .env
  ```
  Последняя команда → `1` (ключ на экран не выводится). Обновить копию `.env` в менеджере паролей. Затем `timedatectl` → `System clock synchronized: yes` и `NTP service: active` (иначе — раздел 1, «Часы сервера»). Затем `ops/deploy.sh` → `CI green: <sha>`, `docker compose ps`: `postgres`, `mcp`, `collector` — `healthy`, `caddy` — `running`. Старый коннектор (адрес с секретом) после деплоя работает как раньше: в чате `status` — ответ без ошибки.
- [ ] **P13.8.2 Вход через OAuth (N51, N53).** На сервере `ops/oauth.sh user-create <логин>` и TOTP в аутентификатор (раздел 1, «Владелец OAuth»). В claude.ai на время проверки выключить старый коннектор tg-reader (Settings → Connectors → переключатель или Disconnect; не удалять). `ops/oauth.sh open`, затем Add custom connector с адресом `https://mcp.mcp-tg-reader.xyz/mcp` и вход (раздел 1, «Подключение коннектора claude.ai (OAuth)»). В новом чате вызвать `status`, `channels list` («тг: покажи каналы») и `mark_read` (после обзора «тг: что нового» сказать «прочитал»). Проверки:
  - на сервере `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT at, tool, ok, client_id, subject FROM tool_calls ORDER BY at DESC LIMIT 5"` → у этих вызовов `subject` = `1`, `client_id` не пуст, `ok` = `t`;
  - N51: `ops/oauth.sh events` → блок `Refused registrations:` — `none`, и есть строка с `login` и `ok` (ваш вход). Строка `auth_method=client_secret_post` (или другое значение) — claude.ai регистрируется не как публичный клиент: сообщить Claude строку целиком;
  - N53: claude.ai → Settings → Connectors → новый коннектор → Disconnect, затем `ops/oauth.sh tokens` → токены этого клиента `revoked …` — отзыв работает. Остались `live` — claude.ai не отозвал токен (возможно, из-за поля `client_secret`, которое требует `/revoke` SDK): сообщить Claude и выполнить `ops/oauth.sh revoke-all`. После проверки подключить коннектор снова (`ops/oauth.sh open`, Connect), старый коннектор удалить или оставить выключенным до P13.8.3.
- [ ] **P13.8.3 Подтверждения и конец старого доступа (A19, N52).** Для нового коннектора выставить «Needs approval» у `mark_read`, `remember`, `memory_rewrite`, `channels` и проверить (раздел 3, «Подтверждение пишущих инструментов»). Выбрать дату, с которой старый способ (адрес с секретом, `MCP_TOKEN`) перестаёт работать, и на сервере `ops/oauth.sh legacy until <ГГГГ-ММ-ДД>` → `OK: legacy secrets accepted until <ГГГГ-ММ-ДД> 00:00 (Asia/Tbilisi)`: старый способ работает по день перед датой включительно. Сразу — `ops/oauth.sh legacy off`; вернуть — `ops/oauth.sh legacy on`. После даты старый коннектор удалить; удаление секретов из кода — задание P14.
- [ ] **Проверка базы перед миграциями 005 и 006.** Нужна, только если на сервере база с данными ещё на версии до P5 или до P7; уже работающий `main` с P7 и новее — шаг пропустить. Миграции рассчитаны на базу без нарушений: при нарушении миграция откатится, `mcp` не стартует. До `ops/deploy.sh` на сервере (только чтение, хэши инвайтов не выводятся):
  ```
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT (SELECT count(*) FROM posts WHERE dup_of = id) AS dup_self, (SELECT count(*) FROM dossier d JOIN posts p ON p.id = d.post_id WHERE d.channel_id <> p.channel_id) AS dossier_bad, (SELECT count(*) FROM forecasts f JOIN posts p ON p.id = f.post_id WHERE f.channel_id <> p.channel_id) AS forecasts_bad, (SELECT count(*) FROM forecasts WHERE (status = 'open') <> (closed_at IS NULL)) AS forecasts_closed, (SELECT count(*) FROM (SELECT 1 FROM dossier WHERE kind = 'note' GROUP BY topic_id, text HAVING count(*) > 1) t) AS notes_dup, (SELECT count(*) FROM (SELECT 1 FROM channels WHERE invite IS NOT NULL GROUP BY invite HAVING count(*) > 1) t) AS invite_dup"
  docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT channel_id, topic_id, post_id, count(*) FROM dossier WHERE post_id IS NOT NULL GROUP BY channel_id, topic_id, post_id, md5(text) HAVING count(*) > 1"
  ```
  Ожидается шесть нулей и `(0 rows)`. Иначе не деплоить и сообщить Claude, какой столбец не 0. Строки второго запроса можно разобрать самому: `SELECT id, kind, date, text FROM dossier WHERE channel_id = <channel_id> AND topic_id = <topic_id> AND post_id = <post_id>` (у `_global` — `channel_id IS NULL`), лишнюю удалить `DELETE FROM dossier WHERE id = <id>`, проверить снова.
- [ ] **Своя правка правил перекрывает `guide.md`.** Проверка на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT key, length(value::text) FROM state WHERE key = 'guide'"`. Строка есть — сохранить правку (`ops/guide.sh show > ~/guide-old.md`; нужное прислать Claude для переноса в `guide.md`), затем `ops/guide.sh clear`. Проверка: `ops/guide.sh show | grep -c refs_only` — не `0`.
- [ ] **Старые лимиты памяти в `state`.** Умолчания (карточка 4500, досье канала 100 000, предупреждение с 90 000) не действуют, если в `state` есть свои строки. Проверка: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SELECT key, value FROM state WHERE key IN ('card_max','dossier_channel_max','dossier_warn')"` → `(0 rows)`. Есть строки, заданные не вами намеренно, — `DELETE FROM state WHERE key IN ('card_max','dossier_channel_max','dossier_warn')` тем же способом. Проверка: в чате `status`, строка `memory:` показывает `dossier X/100 000`.
- [ ] **Догрузка rich-постов.** Посты нового формата Telegram (заголовки, списки, таблицы) до P6 пропускались с июля 2026. На сервере `ops/refetch.sh <число дней с 1 июля 2026 по сегодня>` → по каналу `rewound <канал>: <старый> -> <новый>, read up to <отметка>`, итог `N channels rewound`. Посты ниже отметки «прочитано» вернутся прочитанными: в `fetch_new` их нет, видны через `search` и `channel_posts`. Дождаться прохода коллектора (на большом окне — нескольких), затем `status`: в `last pass … (ok, N new)` заметное `N`, в `errors` нет новых ошибок. Проверка: `search` по слову из rich-поста находит его плоским текстом; `docker compose logs collector | grep "blank message"` не показывает rich-посты (в списке полей нет `rich_message`); другие строки `blank message … dropped; fields: …` — переписать имена полей и сообщить.
- [ ] **Краткий лог ошибок базы (P12.1.5, S05).** После деплоя P12 на сервере: `docker compose exec -T postgres psql -U tgreader -d tgreader -c "SHOW log_error_verbosity"` → `terse`. Показывает `default` — контейнер postgres не пересоздан с новой командой: сообщить Claude (в логе базы могут оставаться строки DETAIL с данными строк, в том числе инвайтами).
- [ ] **Инструкции проекта claude.ai (по желанию).** `skill/project-instructions.md` теперь на английском (с «Answer in Russian»). Старые русские инструкции в проекте «Telegram» работают так же; заменить — claude.ai → проект «Telegram» → Instructions → вставить файл целиком.
- [ ] **Пометки `[photo]` (по желанию).** Rich-посты, собранные до P7, остаются без строк `[photo]`, `[video]` … на месте картинок. `ops/refetch.sh 30` добавит их в посты последних 30 дней (вывод — как в шаге выше). Скрипт обновляет только текст: `is_ad` и `dup_of` не пересчитываются.

### Живые проверки: коллектор
- [ ] **Отметки «прочитано» в Telegram (P8).** Прочитать обзор и вызвать `mark_read`; через ≤ 20 минут (`poll_minutes`) в приложении Telegram у этих каналов нет непрочитанного до последнего поста обзора, в `status` строка `errors` без ошибок отметок. Каналы остались непрочитанными без ошибок — сообщить (Telegram не принял `ReadHistoryRequest`).
- [ ] **Пауза вступлений (N5).** Если `status` покажет `join flood: until HH:MM`, сбор не должен вставать: в следующих проходах `last pass … (ok, N new)` обновляется, у каналов-участников растёт непрочитанное.
- [ ] **Проверка каналов раз в `recheck_hours` (N5, A7).** Через сутки после старта `status` и `channels(action="list")`: в `errors` нет `channels check`; покинутый вручную в Telegram канал показывает `in queue N`, закрытый — ошибку «канал закрыт для аккаунта». Вся проверка падает — сообщить класс ошибки из `errors`.
- [ ] **Выход из архивного канала (N2, N16).** После `channels(action="archive", …)` канал-участник на следующем проходе покидается без ошибки, `member` = нет. Каждый проход висит одна и та же ошибка выхода — сообщить её класс.
- [ ] **Мёртвая сессия (N9).** При плановой смене сессии (или «Настройки → Устройства» → завершить сеанс) в течение прохода `status` показывает `last pass HH:MM (FAILED: <Класс>; check the session: ops/login.sh)`, `docker compose ps` — collector `unhealthy`. Сообщить класс. Затем `ops/login.sh`.
- [ ] **Сетевой сбой (N20).** При первом сбое сети на сервере `status` показывает `last pass HH:MM (FAILED: Telegram unreachable: <Класс>)`, следующий проход проходит сам (`ok, N new`). Collector `unhealthy` дольше трёх проходов при живой сети — `docker compose restart collector` и сообщить.
- [ ] **Канал с username и инвайтом (N22).** Если такой канал попал в «канал закрыт для аккаунта», сообщить: неудачный поиск по `username` не переходит к инвайту.
- [ ] **Пропуски id (spydell_finance).** `docker compose logs collector | grep "blank message"` — есть ли пустые сообщения spydell_finance. Нет — пропуски id в `gaps 7d` объясняются рекламой, удалённой до загрузки истории. Есть — переписать строки (без текста постов) и сообщить.

### Живые проверки: чат
- [ ] **Память P7.** В новом чате проекта: `status` — строка `memory:` с `dossier X/100 000`, после `errors:` строка `gaps 7d: …`; «тг: покажи ссылки досье spydell_finance» → блок `# spydell_finance · refs · N refs in K topics`; вторая запись с другим текстом по тому же посту в той же теме → `entry saved`, тот же текст ещё раз → `entry already saved`, третья по этому посту в теме → `ERROR ref_limit: …`. Сообщить, что не совпало.
- [ ] **Обзор по частям.** При большом непрочитанном (в `status` строки `plan …`): Claude читает часть через `fetch_new(channels=[…])`, даёт обзор части и ждёт «прочитал» или «дальше»; только потом пишет память и вызывает `mark_read` с курсором `fetch_new` и `scope` вида «часть i/K · группы»; следующую часть предлагает в новом чате, где `status` строит план заново (N46). Страницы `fetch_new` идут кругами (у каждого канала есть посты на первой странице), `left` убывает до 0; ответ заметно дольше нескольких секунд — сообщить (N28).
- [ ] **Оценка объёма.** Сравнить оценку `status` (`full ≈ Xk`) с суммой `chars` всех страниц `fetch_new` (попросить Claude сложить). Расхождение больше 10 % — сообщить (константы `POST_LINE_CHARS`, `CHANNEL_LINE_CHARS` в `app/mcp/tools/status.py`); особенно если в частях много `repost of` (дубль, чей оригинал в другой части, выводится в своей).
- [ ] **Ранние просмотры (N31).** Посты моложе суток показывают `views N @Hh` вместо `xN.N`. Проверить, что Claude не выдаёт ранний замер за резонанс; если резонанс в дневном обзоре бесполезен — сообщить.
- [ ] **`mark_read(before_date)`.** Один раз: `mark_read(before_date=<вчера>)`, затем `channel_posts` любого канала — первый непрочитанный пост идёт первым после этой даты. Иначе сообщить (отметка считает, что `msg_id` растёт с датой).
- [ ] **Скорость запросов (A24).** Если `search` или `fetch_new` на живой базе станут медленными — снять `EXPLAIN (ANALYZE)` запроса и сообщить.
- [ ] **Подтверждение пишущих инструментов (A19).** Если шаг раздела 3 не совпадает с тем, что видно в настройках коннектора claude.ai, сообщить настоящие названия пунктов.

### Живые проверки: сервер
- [ ] **Ворота CI в деплое (P11.3.4).** Первый деплой P11 (`b11bf7c`) прошёл без `--no-ci-check`, хотя проверки PR падали из-за лимита Docker Hub. Проверить на GitHub: Actions → `ci` → ветка `main` → прогон для `b11bf7c` (event `push`) зелёный. Если его нет или он красный — ворота пропустили коммит без зелёного CI: сообщить Claude. При следующем деплое в выводе `ops/deploy.sh` должна быть строка `CI green: <sha>` перед `database dump`.
- [ ] **Короткий секрет Caddy (A20).** Один раз: `docker compose --profile prod up -d caddy` с `MCP_TOKEN` короче 32 символов → ошибка в `docker compose logs caddy` и перезапуски; с нормальными секретами `caddy` — `running`. После смены версии образа caddy сверить `command:` в `docker-compose.yml` с командой образа.
- [ ] **Восстановление на новом VPS (N45).** Один раз пройти раздел «Восстановление на новом VPS» на тестовом сервере или сверить по шагам на текущем. `restore done; services not healthy` там ожидаемо (в дампе старый `last_pass`, сессии ещё нет), дальше `ops/oauth.sh after-restore` и `ops/login.sh`. На текущем сервере `ops/restore.sh … tgreader` отзывает все токены OAuth: после него переподключить коннектор (`ops/oauth.sh open`, Connect).

### Замеры для следующего задания
- [ ] **Предел ответа чата (A1).** В новом чате попросить Claude вызвать `echo` с `n` = 20000, 40000, 80000 и сообщить, какие ответы чат принял целиком. Мерить через коннектор OAuth (P13.8.2). По итогам — задание: удалить `echo` (A27), подобрать `page_chars`; старый способ доступа (секрет в пути, заголовок) убирает P14 (N52).
- [ ] **Неделя чтения.** Итоги шага «В конце недели» раздела 3 (расход, размеры памяти, реклама, ложные склейки, лимит Pro) — для подбора `dup_similarity`, регулярки рекламы и лимитов памяти.

### Решения автора
- [ ] **Обрезка без страниц (N35).** `status`, `channels list` и ответ `remember` при переполнении обрезаются с пометкой `[cut, N]`. Делать страницы или закрепить обрезку в Hard rule 8 и концепции.
- [ ] **`PAGE_MIN = 2000`** — константа кода, а не ключ `state`. Оставить или сделать ключом.
- [ ] **`pydantic.Field` в `remember`.** `pydantic` уже в `uv.lock` как зависимость `mcp`, `pyproject.toml` не менялся. Подтвердить, что так можно.
- [ ] **Упрощения:** план частей «часть = K страниц» (`parts.py`); одно SQL-представление видимых строк темы вместо трёх копий; удалить `state.guide` и `ops/guide.sh`; отказаться от динамического скрытия дублей. Какие брать в задание.
- [ ] **Продуктовые идеи:** автовыбор режима в `status` (обычный день ~600 постов не влезает в 3 части `full`); один инструмент `commit` вместо `remember`, `memory_rewrite` и `mark_read`; не повторять текст обзора в `mark_read` (A3); поле `stance` у записей; чтение свёрнутых записей за период.
- [ ] **HMAC-подпись курсора.** Сейчас пост может подсунуть курсор для `mark_read`, ущерб ограничивает `LEAST`.
- [ ] **Остатки:** текст опросов и скрытые ссылки (A21); rate-limit тяжёлых запросов MCP; срок хранения `tool_calls` и `digests` (A23).
- [ ] **Нечёткий `search`** по частому слову законно идёт через Seq Scan; путь через индекс для частых слов тестом не закреплён. Приемлемо ли.
- [ ] **`docker image prune -f` (N42)** в `ops/deploy.sh` чистит висячие образы всего хоста. Если на сервере есть другие проекты Docker — устраивает ли.
- [ ] **Ложные `edited` после P7.** Первая перепроверка после деплоя P7 ставит `edited_at` rich-постам с картинками (новый текст с пометками `[photo]`) и пересчитывает `is_ad`. Ничего не ломается; чинить ли.
- [ ] **`resume` канала-участника (N7)** отвечает «place in queue». Чинить ли.
- [ ] **Снапшот `guide.md`.** Снапшоты `guide_all*` строятся из OVERRIDE в `tests/test_guide.py`, сам `app/mcp/guide.md` снапшотом не закреплён. Нужен ли.
- [ ] **`guide.md` «Adding a channel»** говорит «loads the last 30 days», а глубина задаётся на канал (`history_days`). Поправить текст.
- [ ] **Мелкие решения P5** — подтвердить или отменить: `mark_read(before_date, group)` считает дубли без фильтра; оценка `status` учитывает префикс `> ` один раз на пост; пустая `version` карточки считается 0; `+слово` после пробела тоже скрывается в журнале (ложное срабатывание только в логе); шаг «Копия `.env`» просит `cat .env` в своём терминале; разделы `digest` (~1 930 слов) и `channel` (~1 020) больше ориентира.
