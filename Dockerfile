# One image for mcp and collector (target prod) and for tests/lint (target dev).
FROM python:3.13.18-slim-bookworm AS base
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
# The venv lives outside /app so the dev bind mount does not hide it.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./

FROM base AS dev
RUN uv sync --locked
CMD ["sleep", "infinity"]

FROM base AS prod
RUN uv sync --locked --no-dev
COPY . .
# /session: mount point of the collector's `tgsession` volume; a new named volume copies this
# owner and mode, so the collector (uid 1000) can write the session file.
# chmod: files come in owned by root with the host's mode; a checkout made under umask 077
# (600 files) would be unreadable for uid 1000 (PermissionError on import).
RUN chmod -R a+rX /app \
    && useradd --uid 1000 --create-home app \
    && install -d -o 1000 -g 1000 -m 700 /session
USER 1000
