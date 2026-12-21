"""OAuth owner, switches and reports: `python -m app.cli.oauth <command> …` (`ops/oauth.sh`;
`docs/architecture/oauth.md` «ops»).

    user-create <login>          the user of reader 1: password + new TOTP secret
    user-reset                   new password + TOTP secret of reader 1's user, `reset_at` = now;
                                 tokens stay valid (the incident runbook runs `revoke-all`)
    open [min]                   open the login window (default `oauth_login_open_min`,
                                 at most `oauth_login_open_max_min`)
    close                        close the login window
    unlock                       reset the POST `/login` limits (`login_attempts`)
    legacy on|off|until <date>   legacy secrets: on (no end), off, or on until the start of
                                 YYYY-MM-DD in `state.timezone` (Asia/Tbilisi); stored as UTC
    clients                      registered clients, live tokens of each
    tokens                       unexpired tokens by 8-char hash prefix (never the whole hash)
    events                       recent `oauth_events`, failures in 24 h, login failures
                                 (`login_attempts`), refused registrations by auth method
    revoke-all                   revoke every token, burn unused codes, end pending logins
    after-restore                revoke-all + close, then the legacy state and the last
                                 `users.reset_at` (run by `ops/restore.sh`)

Reports list at most `ROWS` rows each. The password comes from getpass on a tty (typed
twice), else one stdin line; at least `PASSWORD_MIN`
chars; never printed. `user-create` / `user-reset` refuse without `OAUTH_KEY`
and print the `otpauth://` URI and the base32 secret once (the DB keeps its Fernet token).
Each command is one transaction; a refused command writes nothing, prints `ERROR: …` and
exits 1. Times are shown in `state.timezone`.
"""

import argparse
import asyncio
import getpass
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TextIO
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.dates import local_tz, parse_local, show
from app.common.db import connect
from app.common.errors import ToolError
from app.common.state import get_state, set_state
from app.mcp.tools.status import READER
from app.oauth import config, login, secret, store

PASSWORD_MIN = 16
LOGIN_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# Rows per report list (clients, tokens, events, keys, refusals).
ROWS = 50


class Refused(Exception):
    """A command that cannot run: `ERROR: <what>`, nothing written."""

    def __init__(self, what: str) -> None:
        super().__init__(f"ERROR: {what}")


def read_password(stdin: TextIO) -> str:
    """getpass twice on a tty, else one stdin line; refused if shorter than `PASSWORD_MIN`."""
    if stdin.isatty():
        password = getpass.getpass(f"Password ({PASSWORD_MIN}+ chars): ")
        if getpass.getpass("Repeat: ") != password:
            raise Refused("passwords differ. Run the command again")
    else:
        password = stdin.readline().rstrip("\r\n")
    if len(password) < PASSWORD_MIN:
        raise Refused(f"password shorter than {PASSWORD_MIN} chars. Choose a longer one")
    return password


async def _new_secrets(stdin: TextIO) -> tuple[str, bytes, bytes]:
    """(password hash, TOTP secret, its Fernet token); refused without `OAUTH_KEY`."""
    if config.fernet is None:
        raise Refused("OAUTH_KEY missing or invalid: OAuth login off. Set it in .env, recreate mcp")
    password_hash = await secret.hash_password(read_password(stdin))
    totp = secret.new_totp_secret()
    return password_hash, totp, secret.encrypt(totp)


def _totp_lines(totp: bytes, name: str) -> list[str]:
    return [
        "Add to the authenticator app now; shown once, not stored in clear:",
        secret.otpauth_uri(totp, name),
        f"secret (base32): {secret.b32(totp)}",
    ]


async def user_create(conn: AsyncConnection, name: str, stdin: TextIO) -> list[str]:
    if not LOGIN_RE.fullmatch(name):
        raise Refused("login must be 1-64 chars of A-Z a-z 0-9 _ . -")
    password_hash, totp, token = await _new_secrets(stdin)
    if not await login.add_user(conn, name, READER, password_hash, token):
        raise Refused(f"reader {READER} or this login has a user already. Use user-reset")
    return [f"OK: user {name} created for reader {READER}", *_totp_lines(totp, name)]


async def user_reset(conn: AsyncConnection, stdin: TextIO) -> list[str]:
    password_hash, totp, token = await _new_secrets(stdin)
    name = await login.reset_user(conn, READER, password_hash, token)
    if name is None:
        raise Refused(f"reader {READER} has no user. Use user-create <login>")
    return [
        f"OK: user {name} reset: new password and TOTP secret",
        *_totp_lines(totp, name),
        "Tokens stay valid: run ops/oauth.sh revoke-all if they may be stolen",
    ]


async def open_window(conn: AsyncConnection, minutes: int | None) -> list[str]:
    most = await get_state(conn, "oauth_login_open_max_min")
    if minutes is None:
        minutes = await get_state(conn, "oauth_login_open_min")
    if not 1 <= minutes <= most:
        raise Refused(f"minutes must be 1..{most} (state.oauth_login_open_max_min)")
    until = await store.open_login(conn, minutes)
    tz = await local_tz(conn)
    return [
        f"OK: login window open for {minutes} min, until {show(until, tz)} ({tz.key});"
        " a successful consent or ops/oauth.sh close closes it"
    ]


async def close_window(conn: AsyncConnection) -> list[str]:
    await store.close_login(conn)
    return ["OK: login window closed"]


async def unlock(conn: AsyncConnection) -> list[str]:
    return [f"OK: login limits reset, {await login.unlock(conn)} rows deleted"]


async def legacy(conn: AsyncConnection, mode: str, date: str | None) -> list[str]:
    """on = enabled, no end; off = disabled; until = enabled until the start of `date` in
    `state.timezone`, stored as an ISO UTC timestamp with offset (`::timestamptz` in the
    provider). Both keys are written every time."""
    if (mode == "until") != (date is not None):
        raise Refused("only legacy until takes a date: legacy on|off|until YYYY-MM-DD")
    until = None
    if date is not None:
        tz = await local_tz(conn)
        until = parse_local(date, tz)
        if until <= datetime.now(UTC):
            raise Refused("date is not in the future. Use legacy off")
    await set_state(conn, "legacy_enabled", mode != "off")
    await set_state(conn, "legacy_until", until and until.isoformat())
    if mode == "on":
        return ["OK: legacy secrets accepted, no end date"]
    if mode == "off":
        return ["OK: legacy secrets refused"]
    return [f"OK: legacy secrets accepted until {show(until, tz)} ({tz.key})"]


def _text(value: object) -> str:
    """Stored client text (names, event details) for the terminal: non-printable → `?`."""
    return "".join(c if c.isprintable() else "?" for c in str(value))


def _more(shown: int, total: int) -> list[str]:
    return [f"... {total - shown} more not shown"] if total > shown else []


async def clients(conn: AsyncConnection) -> list[str]:
    rows = await store.list_clients(conn, ROWS)
    tz = await local_tz(conn)
    total = rows[0]["total"] if rows else 0
    lines = [f"Clients: {total} (times {tz.key})"]
    for r in rows:
        name = _text(r["name"]) if r["name"] else "-"
        lines.append(
            f"{r['client_id']}  {name}  registered {show(r['created_at'], tz)}"
            f"  live tokens {r['live']}"
        )
    return lines + _more(len(rows), total)


def _token_state(r: dict, tz: ZoneInfo) -> str:
    if r["revoked_at"] is not None:
        return f"revoked {show(r['revoked_at'], tz)}"
    if r["used_at"] is not None:
        return f"used {show(r['used_at'], tz)}"
    return "live"


async def tokens(conn: AsyncConnection) -> list[str]:
    rows = await store.list_tokens(conn, ROWS)
    tz = await local_tz(conn)
    total = rows[0]["total"] if rows else 0
    lines = [f"Unexpired tokens: {total} (hash prefixes, times {tz.key})"]
    for r in rows:
        lines.append(
            f"{r['prefix']}  {r['kind']}  client {r['client_id']}  subject {r['subject']}"
            f"  {_token_state(r, tz)}  created {show(r['created_at'], tz)}"
            f"  expires {show(r['expires_at'], tz)}  scopes {' '.join(r['scopes']) or '-'}"
        )
    return lines + _more(len(rows), total)


async def events(conn: AsyncConnection) -> list[str]:
    tz = await local_tz(conn)
    rows = await store.recent_events(conn, ROWS)
    lines = [f"Recent events (newest {ROWS}, times {tz.key}):"]
    for r in rows:
        parts = [show(r["at"], tz), r["event"], "ok" if r["ok"] else "FAIL"]
        parts += [f"client {r['client_id']}"] if r["client_id"] else []
        parts += [f"ip {r['ip']}"] if r["ip"] else []
        parts += [_text(r["detail"])] if r["detail"] else []
        lines.append("  ".join(parts))
    if not rows:
        lines.append("none")
    failed = await store.failures(conn)
    counts = ", ".join(f"{r['event']} {r['n']}" for r in failed) or "none"
    lines.append(f"Failures in {store.FAIL_HOURS} h: {counts}")
    keys = await login.failing_keys(conn, ROWS)
    lines.append("Login failures since the last success (login_attempts):")
    for key, fails, next_at in keys:
        wait = f", next login after {show(next_at, tz)}" if next_at else ""
        lines.append(f"{key} {fails}{wait}")
    if not keys:
        lines.append("none")
    refused = await store.register_refusals(conn, ROWS)
    lines.append("Refused registrations:")
    for r in refused:
        lines.append(f"{_text(r['detail'])}  count {r['n']}, last {show(r['last'], tz)}")
    if not refused:
        lines.append("none")
    return lines


async def revoke_all(conn: AsyncConnection) -> list[str]:
    count = await store.revoke_all(conn)
    return [f"OK: {count} tokens revoked, unused codes burnt, pending logins ended"]


async def after_restore(conn: AsyncConnection) -> list[str]:
    """`revoke-all` + `close` on a restored DB, then what the backup brought back."""
    lines = await revoke_all(conn)
    lines += await close_window(conn)
    tz = await local_tz(conn)
    until = await get_state(conn, "legacy_until")
    if not await get_state(conn, "legacy_enabled"):
        lines.append("Legacy secrets: refused")
    elif until is None:
        lines.append("Legacy secrets: accepted, no end date")
    else:
        end = datetime.fromisoformat(until)
        if end > datetime.now(UTC):
            lines.append(f"Legacy secrets: accepted until {show(end, tz)} ({tz.key})")
        else:
            lines.append(f"Legacy secrets: refused since {show(end, tz)} ({tz.key})")
    users, reset_at = await login.last_reset(conn)
    if not users:
        lines.append("Last user reset: no user. Run ops/oauth.sh user-create <login>")
    elif reset_at is None:
        lines.append("Last user reset: never")
    else:
        lines.append(f"Last user reset: {show(reset_at, tz)} ({tz.key})")
    if users:
        lines.append("Password or TOTP reset after this backup? Run ops/oauth.sh user-reset")
    return lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ops/oauth.sh", description="OAuth owner, switches")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("user-create").add_argument("login")
    commands.add_parser("user-reset")
    commands.add_parser("open").add_argument("minutes", type=int, nargs="?")
    commands.add_parser("close")
    commands.add_parser("unlock")
    for name in ("clients", "tokens", "events", "revoke-all", "after-restore"):
        commands.add_parser(name)
    switch = commands.add_parser("legacy")
    switch.add_argument("mode", choices=("on", "off", "until"))
    switch.add_argument(
        "date", nargs="?", help="YYYY-MM-DD: legacy ends at its start in state.timezone"
    )
    return parser


COMMANDS = {
    "user-create": lambda conn, a, stdin: user_create(conn, a.login, stdin),
    "user-reset": lambda conn, a, stdin: user_reset(conn, stdin),
    "open": lambda conn, a, stdin: open_window(conn, a.minutes),
    "close": lambda conn, a, stdin: close_window(conn),
    "unlock": lambda conn, a, stdin: unlock(conn),
    "legacy": lambda conn, a, stdin: legacy(conn, a.mode, a.date),
    "clients": lambda conn, a, stdin: clients(conn),
    "tokens": lambda conn, a, stdin: tokens(conn),
    "events": lambda conn, a, stdin: events(conn),
    "revoke-all": lambda conn, a, stdin: revoke_all(conn),
    "after-restore": lambda conn, a, stdin: after_restore(conn),
}


async def run(
    argv: list[str],
    url: str | None = None,
    out: Callable[[str], None] = print,
    stdin: TextIO | None = None,
) -> int:
    """Run one command in one transaction; the process exit code (argparse exits 2 itself).
    Lines (the one-time TOTP print too) are printed only after the commit."""
    args = _parser().parse_args(argv)
    try:
        async with await connect(url) as conn:  # committed on exit, rolled back on an error
            lines = await COMMANDS[args.command](conn, args, stdin or sys.stdin)
    except (Refused, ToolError) as e:
        out(str(e))
        return 1
    for line in lines:
        out(line)
    return 0


def main() -> int:
    try:
        return asyncio.run(run(sys.argv[1:]))
    except Exception as e:  # the URL holds the password: class name only
        print(f"ERROR: oauth command failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
