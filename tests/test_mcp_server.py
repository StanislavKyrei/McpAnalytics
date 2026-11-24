"""MCP server: instructions text and `/healthz` through the ASGI app with its lifespan."""

import re
from pathlib import Path

from psycopg.conninfo import make_conninfo
from starlette.testclient import TestClient

from app.mcp import server
from app.mcp.server import INSTRUCTIONS, build_app, mcp

CONCEPT = Path(__file__).resolve().parents[1] / "docs" / "spec" / "concept-v2.md"


def test_instructions_match_concept():
    """`instructions` is the concept block «Инструкции сервера» verbatim."""
    text = CONCEPT.read_text(encoding="utf-8")
    block = re.search(r"\*\*Инструкции сервера\*\*.*?```text\n(.*?)\n```", text, re.S)
    assert block is not None
    assert INSTRUCTIONS == block.group(1)
    assert mcp.instructions == INSTRUCTIONS
    assert mcp.name == "tg-reader"


def test_healthz_ok(db_commit, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_commit)
    with TestClient(build_app()) as client:
        r = client.get("/healthz")
    assert (r.status_code, r.text) == (200, "ok")
    assert server._pool is None  # closed with the lifespan


def test_healthz_db_down(db_commit, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", make_conninfo(db_commit, dbname="no_such_db"))
    monkeypatch.setattr(server, "HEALTHZ_TIMEOUT_S", 0.5)
    with TestClient(build_app()) as client:
        r = client.get("/healthz")
    assert (r.status_code, r.text) == (503, "db unavailable")
    assert "no_such_db" not in r.text


def test_healthz_without_lifespan():
    r = TestClient(build_app()).get("/healthz")
    assert r.status_code == 503
