"""Interactive Telegram login: `ops/login.sh` -> `python -m app.collector.login`.

Writes the session file `/session/tg.session` (mode 600). The auth calls (send code, sign in,
2FA) are made by Telethon's `client.start()`, not through `Tg`: they touch only this account's
own session, never a channel. The code and the 2FA password are read without echo; errors show
the exception class name only. Already logged in -> nothing is asked.
"""

import asyncio
import inspect
import os
import sys
from collections.abc import Callable
from getpass import getpass
from pathlib import Path
from typing import Any

from telethon import TelegramClient

from app.common.config import Config, load

SESSION = Path("/session/tg.session")


def _client(session: Path, api_id: int, api_hash: str) -> Any:
    return TelegramClient(str(session), api_id, api_hash)


async def login(
    cfg: Config,
    *,
    session: Path = SESSION,
    make_client: Callable[[Path, int, str], Any] = _client,
    out: Callable[[str], Any] = print,
) -> int:
    """Log in interactively and save the session; returns the process exit code."""
    if cfg.tg_api_id is None or not cfg.tg_api_hash:
        out("ERROR: TG_API_ID or TG_API_HASH is not set. Set both in .env, then rerun login.")
        return 1
    if not session.parent.is_dir():
        out(f"ERROR: {session.parent} does not exist. Run login in the collector container.")
        return 1
    old_umask = os.umask(0o077)  # the session file is never readable by others, even briefly
    try:
        client = make_client(session, cfg.tg_api_id, cfg.tg_api_hash)
        try:
            await client.start(
                phone=lambda: input("Phone number (international format): "),
                code_callback=lambda: getpass("Login code from Telegram (hidden): "),
                password=lambda: getpass("2FA password (hidden): "),
            )
        finally:
            done = client.disconnect()
            if inspect.isawaitable(done):
                await done
    except Exception as e:
        out(f"ERROR: login failed ({type(e).__name__}). Check the phone and code, then rerun.")
        return 1
    finally:
        os.umask(old_umask)
        if session.exists():
            session.chmod(0o600)
    out(f"Logged in. Session saved to {session} (mode 600).")
    return 0


def main() -> None:
    sys.exit(asyncio.run(login(load())))


if __name__ == "__main__":
    main()
