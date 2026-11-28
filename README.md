# tg-reader

Сервер на VPS собирает посты ~30 Telegram-каналов в PostgreSQL и через MCP отдаёт их и память каналов в чат Claude (веб, Desktop, телефон). Анализ делает Claude в чате, на сервере LLM нет.

- Требования: `docs/spec/concept-v2.md`
- Что сделать самому: `docs/CHECKLIST.md`
- Инструкция проекта «Telegram» в claude.ai и скил `tg-digest`: `skill/` (как подключить — `docs/CHECKLIST.md`, пункт 5)
- Правила для Claude Code: `CLAUDE.md`; команды `/task` и `/auto` — `.claude/commands/`
- Текущие задания: `docs/tasks/STATUS.md`
- Что менялось по заданиям: `CHANGELOG.md`

Старт разработки: `/task docs/requests/P1-mvp.md`, затем `/auto P1 1` в auto mode.
