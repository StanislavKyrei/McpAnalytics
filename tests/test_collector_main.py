"""`python -m app.collector` entry (`app/collector/__main__.py`): a crash hides its text (N25)."""

import logging

import psycopg
import pytest

import app.collector.__main__ as entry
from app.common.config import Config
from app.common.db import connect

SECRET = "secret-value-42"


def test_crash_logs_class_and_frames_only(db_commit, monkeypatch, caplog):
    async def crash(cfg):
        async with await connect(cfg.database_url, autocommit=True) as conn:
            await conn.execute("CREATE TEMP TABLE t (x text PRIMARY KEY)")
            await conn.execute("INSERT INTO t VALUES (%s)", (SECRET,))
            await conn.execute("INSERT INTO t VALUES (%s)", (SECRET,))  # key in the error detail

    monkeypatch.setattr(entry, "load", lambda: Config(database_url=db_commit))
    monkeypatch.setattr(entry, "main", crash)
    caplog.set_level(logging.ERROR, logger=entry.__name__)
    with pytest.raises(SystemExit) as stop:
        entry.run()
    assert stop.value.code == 1
    assert isinstance(stop.value.__context__, psycopg.errors.UniqueViolation)
    assert SECRET in str(stop.value.__context__)  # the text that must stay out of the log
    (record,) = caplog.records
    text = record.getMessage()
    assert text.startswith("collector crashed: UniqueViolation\n")
    assert "in run" in text and "in crash" in text
    assert SECRET not in text and "DETAIL" not in text and "duplicate key" not in text
