# Task status

Statuses: `waiting`, `in progress`, `stopped: <subtask> — <reason>`, `done`.
A plan lives in `docs/tasks/<branch without task/>.md` and is removed when done (history in git). A plan reaches `main` only through a PR with green CI (`static`, `test`, `smoke`); the author pushes, opens and merges it. Commit = the merge into `main`, or the last commit of the plan.
The author's steps: `docs/CHECKLIST.md` «Открытые шаги».

| Task | Branch | Status | Commit |
| --- | --- | --- | --- |
| P1 — tg-reader MVP | main | done | a3ebbe1 |
| P2 — Claude files from the code, problem registry | task/P2-claude-files | done | 9bd5ec0 |
| P3 — channel subscription, digest in parts | task/P3-subscribe-parts | done | cad367a |
| P4 — fixes before launch | task/P4-prod-fixes | done | 0ea1a3a |
| P5 — fixes from the external review | task/P5-review-fixes | done | 187255c |
| P6 — rich Telegram posts, refetch | task/P6-rich-messages | done | 8310155 |
| P7 — channel memory tuning | task/P7-memory-tuning | done | 8890444 |
| P8 — read marks sent to Telegram | task/P8-tg-read-marks | done | fa3205a |
| P9 — public MIT license | task/P9-license | done | 149ef19 |
| P10 — AGENTS.md, English agent docs, docs checked against the code | task/P10-agents-md | done | — |
| P11 — git workflows, CI on PRs, smoke tests, deploy of a green main | task/P11-ci-workflows | done | b11bf7c |
| P12 — fixes from the S01–S19 audit | task/P12-audit-fixes | done | 5095332 |
| P13 — OAuth 2.1 authorization of the MCP server | task/P13-oauth | stopped: 8.1 — author: PR, merge, OAUTH_KEY in .env, deploy | — |
