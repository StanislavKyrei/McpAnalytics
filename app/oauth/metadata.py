"""OAuth discovery (`docs/architecture/oauth.md` «Metadata»): the authorization server metadata
(RFC 8414) and the protected resource metadata (RFC 9728) of `/mcp`.

Own routes that shadow the SDK ones (the server puts them first): the SDK metadata lists the
`client_secret_*` auth methods and `valid_scopes`, which this server does not use. Plain JSON
without CORS: claude.ai fetches them server-side. URLs only from `config` (`MCP_PUBLIC_URL`).
"""

from mcp.server.auth.handlers.metadata import MetadataHandler, ProtectedResourceMetadataHandler
from mcp.server.auth.routes import build_metadata
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from pydantic import AnyHttpUrl
from starlette.routing import Route

from app.oauth import config
from app.oauth.scopes import OFFLINE, TG_SCOPES

AS_PATH = "/.well-known/oauth-authorization-server"
# RFC 9728 §3.1 path of the resource `<MCP_PUBLIC_URL>/mcp`.
PRM_PATH = "/.well-known/oauth-protected-resource/mcp"
# Public clients only (DCR refuses other methods): no client secret anywhere.
AUTH_METHODS = ["none"]


def auth_server(issuer: str) -> OAuthMetadata:
    """SDK `build_metadata` (endpoints, grant and response types, `/register`, `/revoke`)
    with own auth methods, scopes and PKCE; no CIMD. `issuer` is validated from the string:
    a bare `AnyHttpUrl` would gain a trailing slash and differ from the PRM issuer."""
    meta = build_metadata(
        AnyHttpUrl(issuer),
        None,
        ClientRegistrationOptions(enabled=True),
        RevocationOptions(enabled=True),
    )
    return OAuthMetadata.model_validate(
        meta.model_dump()
        | {
            "issuer": issuer,
            "token_endpoint_auth_methods_supported": AUTH_METHODS,
            "revocation_endpoint_auth_methods_supported": AUTH_METHODS,
            "scopes_supported": [*TG_SCOPES, OFFLINE],
            "code_challenge_methods_supported": ["S256"],
        }
    )


def protected_resource(resource: str, issuer: str) -> ProtectedResourceMetadata:
    """PRM of `/mcp`: `resource` as given (claude.ai compares it with the connector URL),
    the `tg:*` scopes (claude.ai requests these + `offline_access`), one issuer."""
    return ProtectedResourceMetadata.model_validate(
        {"resource": resource, "authorization_servers": [issuer], "scopes_supported": [*TG_SCOPES]}
    )


def routes() -> list[Route]:
    """GET routes of both documents from `config.ISSUER`, `config.RESOURCE`."""
    as_meta = MetadataHandler(auth_server(config.ISSUER))
    prm = ProtectedResourceMetadataHandler(protected_resource(config.RESOURCE, config.ISSUER))
    return [
        Route(AS_PATH, endpoint=as_meta.handle, methods=["GET"]),
        Route(PRM_PATH, endpoint=prm.handle, methods=["GET"]),
    ]
