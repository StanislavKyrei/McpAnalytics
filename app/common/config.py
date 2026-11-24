"""Environment -> frozen config. Secrets are kept out of `repr` so they never reach logs."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    database_url: str = field(repr=False)
    tg_api_id: int | None = None
    tg_api_hash: str | None = field(default=None, repr=False)
    healthcheck_url: str | None = field(default=None, repr=False)


def load(env: Mapping[str, str] = os.environ) -> Config:
    """Read the config from `env`; empty values count as unset."""
    url = env.get("DATABASE_URL") or ""
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Set it in docker-compose.yml.")
    api_id = env.get("TG_API_ID") or None
    if api_id is not None and not api_id.isdigit():
        raise RuntimeError("TG_API_ID is not an integer. Fix it in .env.")
    return Config(
        database_url=url,
        tg_api_id=int(api_id) if api_id else None,
        tg_api_hash=env.get("TG_API_HASH") or None,
        healthcheck_url=env.get("HEALTHCHECK_URL") or None,
    )
