# tg-reader architecture

One place for what the code does not show in a minute. Read by topic, not all at once.
Each topic names its source section of `docs/spec/concept-v2.md` and was reconciled with the code; on a mismatch the code is right, and the topic is fixed in the same subtask. A new topic → a line below.
Layout, hard rules, glossary — root `CLAUDE.md`; per-folder contracts — the folder's `CLAUDE.md`; multi-module checklists — `docs/RECIPES.md`; the author's manual steps — `docs/CHECKLIST.md`.

## Contents

- `collector.md` — request wrapper and FloodWait, normalization, ads and duplicates, login, poll loop, recheck, joins and leaving, channel import (concept «Коллектор»)
- `database.md` — migrations, tables by writer, `state` keys with defaults, readers and writers (concept «База данных»)
- `mcp-tools.md` — server and transport, DB pool, `/healthz`, refs / cursor / dates, formatters, call log, each tool, `echo` (concept «MCP-сервер»)
- `memory.md` — levels, no duplicates, shared helpers, `memory_read`, `remember`, `memory_rewrite`, SSH commands (concept «Память»)
- `guide.md` — `app/mcp/guide.md` sections, serving and the `state.guide` override (concept «Правила, скил и сценарии»)
- `deploy.md` — Caddy access, logs, server setup, deploy, backups, secret rotation, compose services and profiles, env names, checking the `Caddyfile` (concept «Доступ, безопасность, развёртывание»)

## Known problems

`docs/audit/2026-11-26.md` — registry of known problems (Russian). `A<n>` / `N<n>` in topics and folder `CLAUDE.md` «Known issues» = a row there; its «Группировка для P3» is the input of P3.
