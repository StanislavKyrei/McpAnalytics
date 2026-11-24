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
  В `nano` заменить `MCP_DOMAIN=mcp.example.com` на `mcp.<домен>`; `COMPOSE_PROFILES=prod` и `ALLOWED_IPS` оставить как есть; `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` — в пункте 2. Сохранить: Ctrl+O, Enter, Ctrl+X. Проверка без вывода значений: `awk -F= '/^(POSTGRES_PASSWORD|MCP_PATH_SECRET|MCP_TOKEN)=/{print $1, length($2)}' .env` → у каждого `48`. Пустой `MCP_PATH_SECRET` открыл бы MCP по адресу `//mcp` — деплой с секретом короче 32 символов не запустится.
- [ ] **Деплой.** На сервере: `cd /srv/tg-reader && ops/deploy.sh` (если «Permission denied» — `bash ops/deploy.sh`), затем `docker compose ps` — `postgres`, `mcp` в состоянии `healthy`, `caddy` — `running`.
- [ ] **Проверка снаружи.** С ПК: `curl -s -o /dev/null -w "%{http_code}" https://mcp.<домен>/` → `404` (сертификат получен, без секрета доступа нет; в PowerShell писать `curl.exe`). Сообщить Claude «деплой ок» и вывод `docker compose ps`.
- [ ] Остановить старую систему (`D:\Project\Analytics` на старом сервере) до запуска нового коллектора: аккаунт тот же, две сессии одновременно нельзя.

## 2. Нужно к пункту 2 (коллектор)

- [ ] `api_id` и `api_hash` аккаунта-коллектора (my.telegram.org) — только в `.env` на сервере.
- [ ] SIM-карта аккаунта активна, пароль 2FA известен; вход выполняется один раз скриптом `ops/login.sh` по SSH.
- [ ] После нового входа — завершить старую сессию в Telegram: Настройки → Устройства.
- [ ] Файл `channels.csv` по образцу `ops/channels.example.csv`: `target` (@username или инвайт-ссылка), `groups` (через `;`), `side`. Файл не коммитится.

## 3. Регулярно

- [ ] Раз в неделю скачивать дамп базы на ПК: `ops/pull-backup.sh` из WSL (появится в пункте 2). `status` в чате напомнит, если прошло больше 7 дней.

## Открытые шаги

Сюда `/auto` дописывает ручные шаги, оставшиеся после выполнения плана.
