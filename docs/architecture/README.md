# tg-reader architecture

How the code works where it does not show in a minute. Read by topic, not all at once. Each topic names its source section of `docs/concept.md` and matches the code; on a mismatch the code is right and the topic is fixed in the same change. A new topic → a line below.

Topics hold the details; folder `AGENTS.md` files hold only what to watch when editing that folder and point here. Layout, hard rules, glossary — root `AGENTS.md`; multi-module checklists — `docs/RECIPES.md`; the author's manual steps — `docs/CHECKLIST.md`.

## Contents

- `collector.md` — request wrapper and FloodWait, normalization, ads and duplicates, login, poll loop, read marks in Telegram, recheck, refetch, joins and leaving, channel import (concept «Collector»)
- `database.md` — migrations, tables by writer, indexes the code depends on, `state` keys with defaults, readers and writers (concept «Database»)
- `mcp-tools.md` — server and transport, DB pool, `/healthz`, formatters, call log, each tool, `echo` (concept «MCP server»)
- `memory.md` — levels, no duplicates, shared helpers, `memory_read`, `remember`, `memory_rewrite`, SSH commands (concept «Memory»)
- `guide.md` — `app/mcp/guide.md` sections, serving and the `state.guide` override (concept «Rules, skill and scenarios»)
- `deploy.md` — Caddy access, logs, server setup, deploy, backups, secret rotation, compose services and profiles, env names, CI, checking the `Caddyfile` (concept «Access, security, deployment»)
- `oauth.md` — OAuth 2.1 server for the claude.ai connector (P13): flows, SDK facts, tables, `state` keys, scopes, tokens, login window, pages, metadata, write limits, Caddy routes, env, `ops/oauth.sh`, incident runbook, threats (concept «Access, security, deployment» → MCP access)

## Known problems

`docs/audit/known-issues.md`: open problems only. `A<n>` / `N<n>` in topics and folder `AGENTS.md` «Known issues» = a row there; an ID that is no longer there was fixed.
