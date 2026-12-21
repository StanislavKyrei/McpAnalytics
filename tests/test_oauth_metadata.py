"""OAuth discovery documents (`app/oauth/metadata.py`): AS metadata and PRM of `/mcp`."""

import json
from urllib.parse import urlsplit

from mcp.server.auth.routes import build_resource_metadata_url
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app.common.db import make_pool
from app.oauth import config, metadata
from tests.oauth_util import BASE_URL, make_app


def get(path: str):
    with TestClient(Starlette(routes=metadata.routes()), base_url=BASE_URL) as client:
        return client.get(path, headers={"Origin": "https://claude.ai"})


def pretty(body: dict) -> str:
    return json.dumps(body, indent=2, ensure_ascii=False) + "\n"


def test_auth_server_snapshot(snapshot):
    r = get(metadata.AS_PATH)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    assert "access-control-allow-origin" not in r.headers
    body = r.json()
    assert body["issuer"] == config.ISSUER
    assert body["token_endpoint_auth_methods_supported"] == ["none"]
    assert "client_id_metadata_document_supported" not in body
    snapshot("oauth_as_metadata", pretty(body))


def test_protected_resource_snapshot(snapshot):
    r = get(metadata.PRM_PATH)
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers
    body = r.json()
    assert body["resource"] == config.RESOURCE
    assert body["authorization_servers"] == [config.ISSUER]
    snapshot("oauth_prm", pretty(body))


def test_prm_path_is_the_sdk_one():
    """The SDK 401 points `resource_metadata` at this path."""
    url = build_resource_metadata_url(AnyHttpUrl(config.RESOURCE))
    assert urlsplit(str(url)).path == metadata.PRM_PATH


def test_urls_from_public_url_exactly():
    issuer = "https://tg.example.org"
    meta = json.loads(metadata.auth_server(issuer).model_dump_json(exclude_none=True))
    assert meta["issuer"] == issuer
    assert meta["authorization_endpoint"] == f"{issuer}/authorize"
    assert meta["token_endpoint"] == f"{issuer}/token"
    assert meta["registration_endpoint"] == f"{issuer}/register"
    assert meta["revocation_endpoint"] == f"{issuer}/revoke"
    prm = json.loads(
        metadata.protected_resource(f"{issuer}/mcp", issuer).model_dump_json(exclude_none=True)
    )
    assert prm["resource"] == f"{issuer}/mcp"
    assert prm["authorization_servers"] == [issuer]


def test_shadows_sdk_route(db_commit):
    """First match wins: next to the SDK auth routes the own document is served."""
    with TestClient(make_app(make_pool(db_commit)), base_url=BASE_URL) as client:
        body = client.get(metadata.AS_PATH).json()
    assert body["token_endpoint_auth_methods_supported"] == ["none"]
    assert body["scopes_supported"] == ["tg:read", "tg:write", "tg:delete", "offline_access"]
