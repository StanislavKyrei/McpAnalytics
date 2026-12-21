"""`app/oauth/scopes.py`: every registered tool and every `channels` action has a scope;
`require_scope` and its `insufficient_scope` line."""

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from app.common.errors import ToolError
from app.mcp.server import mcp
from app.mcp.tools.channels import ACTIONS
from app.oauth import scopes

pytestmark = pytest.mark.anyio


async def test_every_tool_and_action_has_scope():
    names = {t.name for t in await mcp.list_tools()}
    assert names - {"channels"} == set(scopes.TOOLS)
    assert "channels" in names
    assert set(ACTIONS) == set(scopes.CHANNELS)
    for name in names - {"channels"}:
        assert scopes.needed(name) in scopes.TG_SCOPES
    for action in ACTIONS:
        assert scopes.needed("channels", action) in scopes.TG_SCOPES


def test_map():
    assert scopes.needed("status") == "tg:read"
    assert scopes.needed("remember") == "tg:write"
    assert scopes.needed("channels", "list") == "tg:read"
    assert scopes.needed("channels", "set_side") == "tg:write"
    assert scopes.needed("channels", "set_groups") == "tg:delete"
    assert scopes.needed("channels", "archive") == "tg:delete"
    assert scopes.OFFLINE not in scopes.TG_SCOPES
    with pytest.raises(KeyError):
        scopes.needed("channels", "drop")
    with pytest.raises(KeyError):
        scopes.needed("nope")


@pytest.fixture
def token_scopes():
    """`token_scopes(list)` puts an access token with these scopes in the SDK auth contextvar,
    as `AuthContextMiddleware` does for an HTTP request."""
    tokens = []

    def put(granted: list[str]) -> None:
        token = AccessToken(token="t", client_id="c1", scopes=granted)
        tokens.append(auth_context_var.set(AuthenticatedUser(token)))

    yield put
    for t in reversed(tokens):
        auth_context_var.reset(t)


def test_require_scope_without_token_allows_all():
    scopes.require_scope("remember")
    scopes.require_scope("channels", "archive")


def test_require_scope_line(token_scopes, snapshot):
    token_scopes([scopes.READ])
    scopes.require_scope("status")
    scopes.require_scope("channels", "list")
    lines = []
    for tool, action in [("remember", None), ("channels", "archive")]:
        with pytest.raises(ToolError) as err:
            scopes.require_scope(tool, action)
        assert err.value.code == "insufficient_scope"
        lines.append(str(err.value))
    snapshot("scope_error", "\n".join(lines) + "\n")
    token_scopes([*scopes.TG_SCOPES])
    scopes.require_scope("channels", "set_groups")
