# Dependency licenses

The project is MIT (`LICENSE`, `pyproject.toml` `license`). Checked 07.12.2026 (task P9) before the repository went public. Package license source: the installed package's metadata in the `dev` container (`importlib.metadata`: `License-Expression`, `License`, `License ::` classifiers). Image license source: the `org.opencontainers.image.licenses` label (`docker image inspect`), else the project's known license («per project site»). Versions: `pyproject.toml` (= `uv.lock`), image tags in `Dockerfile` and `docker-compose.yml`.

| Package / image | Version | Kind | License (SPDX) | MIT-compatible | Note |
| --- | --- | --- | --- | --- | --- |
| `cryptography` | 50.0.2 | direct | Apache-2.0 OR BSD-3-Clause | yes | `License-Expression`. Added by P13 (OAuth); was already locked via `pyjwt[crypto]` (from `mcp`). |
| `mcp` | 2.3.0 | direct | MIT | yes | Metadata `License` + classifier (`License-Expression` empty). |
| `Telethon` | 1.46.0 | direct | MIT | yes | |
| `psycopg[binary]` | 3.3.9 | direct | LGPL-3.0-only | yes | Used as an unmodified library, not vendored; distributing the built image carries the LGPL terms (license text, replaceable library). The `psycopg-binary` wheel bundles libpq (PostgreSQL License) and OpenSSL. |
| `psycopg-pool` | 3.3.3 | direct | LGPL-3.0-only | yes | As `psycopg`. |
| `uvicorn` | 0.54.0 | direct | BSD-3-Clause | yes | |
| `pytest` | 9.2.0 | dev | MIT | yes | Not in the prod image (`uv sync --no-dev`). |
| `pytest-xdist` | 3.8.0 | dev | MIT | yes | Not in the prod image. |
| `ruff` | 0.17.6 | dev | MIT | yes | Not in the prod image. |
| `postgres` | 18.7 | image | PostgreSQL | yes | Per project site. A separate service; Debian packages inside under their own licenses. |
| `caddy` | 2.11.9 | image | Apache-2.0 | yes | Image label. A separate service (profile `prod`). |
| `python` (base) | 3.13.18-slim-bookworm | image | PSF-2.0 | yes | Per project site. Base of `mcp`, `collector`, `dev`; GPL system tools inside are separate programs. |
| `uv` (copied into the image) | 0.13.9 | image | MIT OR Apache-2.0 | yes | Per project site; a build tool binary. |

Result: no GPL/AGPL copyleft among direct dependencies; LGPL (psycopg, psycopg-pool) is compatible.

## Adding or bumping a dependency

A dependency change is its own task (root `AGENTS.md` «Stack», Hard rule 10). In it: read the new version's license from the installed metadata in `dev` (`python -c "import importlib.metadata as m; print(m.metadata('<pkg>')['License-Expression'])"`), update the row above, and stop if it is GPL/AGPL or unknown.

Before committing anything that might hold a secret, the masked-search procedure of P9 applies: `git grep -nIE` for API hashes, tokens, invites, phones, IPs and real domains; report findings masked (first 3 chars + `…` + length). Details: `git show 77daefc -- docs/audit/licenses.md`.
