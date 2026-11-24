# tg-reader architecture

One place for what the code does not show in a minute. Read by topic, not all at once.
Until a topic file exists, its source is the named section of `docs/spec/concept-v2.md`; the subtask that builds the module creates the topic (from the concept section, updated to match the code). On a mismatch the code is right, and the topic is fixed in the same subtask.
Layout, hard rules, glossary — root `CLAUDE.md`; multi-module checklists — `docs/RECIPES.md`; the author's manual steps — `docs/CHECKLIST.md`.

## Contents (planned)

- `docs/architecture/collector.md` — poll loop, channel states, joins and limits, recheck, ads, duplicates, albums, FloodWait (concept «Коллектор»)
- `docs/architecture/database.md` — tables, indexes, `CHECK`s, `state` keys and defaults, migrations (concept «База данных»)
- `docs/architecture/mcp-tools.md` — the 11 tools: arguments, output formats, errors, `ref` and `cursor`, page budget (concept «MCP-сервер»)
- `docs/architecture/memory.md` — cards, heads, dossier rows, summaries, forecasts, limits, compaction, rollback (concept «Память»)
- `docs/architecture/guide.md` — what `guide.md` sections contain and how they are served and overridden (concept «Правила, скил и сценарии»)
- `docs/architecture/deploy.md` — Caddy access rules, compose services, backups, deploy, secret rotation (concept «Доступ, безопасность, развёртывание»)
