"""OAuth env (`docs/architecture/oauth.md` «Env»): the public URL, issuer, resource, the
legacy Bearer digest and the Fernet key.

Read once at import (the `mcp` server object is built at import too). Absolute URLs come only
from here, never from `Host` or `X-Forwarded-*`.
"""

import logging
import os
import re
from collections.abc import Mapping

from cryptography.fernet import Fernet
from pydantic import AnyHttpUrl, ValidationError

from app.oauth.store import digest

log = logging.getLogger(__name__)

DEFAULT_PUBLIC_URL = "https://localhost"
# A shorter `MCP_TOKEN` turns legacy Bearer access off (= `ops/deploy.sh` `SECRET_MIN`).
LEGACY_MIN = 32
# `OAUTH_KEY`: urlsafe base64 of 32 bytes (oauth.md «Secrets»).
KEY_RE = re.compile(r"[A-Za-z0-9_-]{43}=")


def public_url(env: Mapping[str, str] = os.environ) -> str:
    """`MCP_PUBLIC_URL` (empty = unset → `https://localhost`) without a trailing slash."""
    return (env.get("MCP_PUBLIC_URL") or DEFAULT_PUBLIC_URL).rstrip("/")


def legacy_digest(env: Mapping[str, str] = os.environ) -> str | None:
    """`digest(MCP_TOKEN)`, or None (legacy Bearer off) if it is shorter than `LEGACY_MIN`.
    Only the digest is kept: the value never stays in memory, logs or errors."""
    value = env.get("MCP_TOKEN") or ""
    return digest(value) if len(value) >= LEGACY_MIN else None


def load_fernet(env: Mapping[str, str] = os.environ) -> Fernet | None:
    """`Fernet(OAUTH_KEY)`, or None (OAuth login off) and one log line without the value if
    the key is missing or invalid."""
    value = env.get("OAUTH_KEY") or ""
    if not value:
        log.warning("OAUTH_KEY not set: OAuth login off")
        return None
    if KEY_RE.fullmatch(value):
        try:
            return Fernet(value)
        except ValueError:
            pass
    log.warning("OAUTH_KEY invalid (need urlsafe base64 of 32 bytes): OAuth login off")
    return None


PUBLIC_URL = public_url()
ISSUER = PUBLIC_URL
RESOURCE = f"{PUBLIC_URL}/mcp"
LEGACY_DIGEST = legacy_digest()
fernet = load_fernet()


def _canonical(url: str) -> str:
    return str(AnyHttpUrl(url)).removesuffix("/")


def same_resource(resource: str, expected: str = RESOURCE) -> bool:
    """True if `resource` names `expected` the way the SDK bearer check compares them: as
    `AnyHttpUrl` (host case and a default port do not matter), a trailing slash aside."""
    try:
        return _canonical(resource) == _canonical(expected)
    except ValidationError:
        return False
