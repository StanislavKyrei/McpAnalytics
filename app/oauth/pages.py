"""Login and consent pages of the OAuth flow (`docs/architecture/oauth.md` «Pages»).

`routes(provider)` returns Starlette routes for `custom_route` (server) or `make_app` (tests).
Every page: one inline `<style>` allowed by its CSP hash, the `HEADERS`, output through `esc`.
404 unless `OAUTH_KEY` is set, the login window is open and the `tx` names a live pending row
(`/consent`: a logged-in one).
"""

import base64
import hashlib
import hmac
import html
import secrets
from typing import Any

from mcp.server.auth.provider import construct_redirect_uri
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from app.oauth import config, login, store
from app.oauth.provider import Provider
from app.oauth.scopes import DELETE, READ, TG_SCOPES, WRITE

# The `tx` of the pending row, set by GET `/login` (`__Host-`: Secure, Path=/, no Domain).
COOKIE = "__Host-tgr_tx"

STYLE = (
    "body{font-family:system-ui,sans-serif;max-width:26rem;margin:2rem auto;padding:0 1rem;"
    "color:#222}label{display:block;margin:.8rem 0 .2rem}"
    "input{width:100%;box-sizing:border-box;padding:.5rem;font-size:1rem}"
    "input[type=checkbox]{width:auto;margin-right:.5rem}fieldset{margin-top:1rem}"
    "button{margin-top:1.2rem;padding:.6rem 1.2rem;font-size:1rem}"
)
STYLE_HASH = base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
# `same-origin`, not `no-referrer`: the POST would send `Origin: null`. No `form-action`:
# Chrome applies it to the redirect after a POST.
HEADERS = {
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        f"default-src 'none'; style-src 'sha256-{STYLE_HASH}'; frame-ancestors 'none';"
        " base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str) -> HTMLResponse:
    """A full page: `title` is escaped here, `body` is HTML built with `esc`."""
    text = (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)}</title><style>{STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )
    return HTMLResponse(text, headers=HEADERS)


def not_found() -> Response:
    return PlainTextResponse("Not Found", status_code=404, headers=HEADERS)


def login_form(csrf: str) -> HTMLResponse:
    body = (
        "<h1>Вход в tg-reader</h1>"
        "<p>Подключение коннектора Claude к tg-reader.</p>"
        '<form method="post" action="/login">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        '<label for="login">Логин</label>'
        '<input id="login" name="login" autocomplete="username" required>'
        '<label for="password">Пароль</label>'
        '<input id="password" name="password" type="password"'
        ' autocomplete="current-password" required>'
        '<label for="code">Код из приложения</label>'
        '<input id="code" name="code" inputmode="numeric" autocomplete="one-time-code"'
        ' maxlength="6" required>'
        '<button type="submit">Войти</button>'
        "</form>"
    )
    return page("Вход в tg-reader", body)


def login_failed() -> HTMLResponse:
    """The one answer to every refused POST `/login` (limit, Origin, CSRF, wrong login)."""
    body = (
        "<h1>Вход не удался</h1>"
        "<p>Вернитесь назад и попробуйте снова через несколько секунд с новым кодом.</p>"
    )
    response = page("Вход не удался", body)
    response.status_code = 400
    return response


# Consent checkbox texts (`docs/architecture/oauth.md` «Scopes»); `offline_access` has no box.
SCOPE_TEXT = {
    READ: "чтение постов, памяти и списка каналов",
    WRITE: "отметки «прочитано», запись в память, добавление и настройка каналов",
    DELETE: "архивирование каналов и сброс групп",
}


def age(seconds: int) -> str:
    """Plain «N мин M с» (or «M с»): no absolute time on the pages."""
    minutes, rest = divmod(max(seconds, 0), 60)
    return f"{minutes} мин {rest} с" if minutes else f"{rest} с"


def consent_form(view: dict[str, Any], csrf: str) -> HTMLResponse:
    """`view` = `store.consent_view`: client name, last 6 chars of `client_id`, ages, a box per
    requested `tg:*` scope (`tg:delete` unchecked). Never `logo_uri` / `client_uri`."""
    boxes = "".join(
        f'<label><input type="checkbox" name="scope" value="{esc(s)}"'
        f"{'' if s == DELETE else ' checked'}>{esc(s)}: {esc(SCOPE_TEXT[s])}</label>"
        for s in view["params"]["scopes"]
        if s in TG_SCOPES
    )
    body = (
        "<h1>Подключение коннектора</h1>"
        "<p><strong>Вы добавляете коннектор прямо сейчас?</strong>"
        " Если нет, нажмите «Отмена».</p>"
        f"<p>Клиент: {esc(view['client_name'] or 'без имени')},"
        f" id …{esc(view['client_id'][-6:])}<br>"
        f"Зарегистрирован {age(view['client_age_s'])} назад<br>"
        f"Запрос создан {age(view['pending_age_s'])} назад</p>"
        '<form method="post" action="/consent">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        f"<fieldset><legend>Разрешить</legend>{boxes}</fieldset>"
        '<button type="submit" name="action" value="allow">Разрешить</button> '
        '<button type="submit" name="action" value="deny">Отмена</button>'
        "</form>"
    )
    return page("Подключение коннектора", body)


def consent_failed() -> HTMLResponse:
    """The answer to a POST `/consent` refused by Origin, `Sec-Fetch-Site` or CSRF."""
    body = (
        "<h1>Подтверждение не удалось</h1>"
        "<p>Вернитесь назад, обновите страницу и попробуйте снова.</p>"
    )
    response = page("Подтверждение не удалось", body)
    response.status_code = 400
    return response


def same_origin(request: Request) -> bool:
    """`Origin` is exactly `MCP_PUBLIC_URL` (`null` or none refused); `Sec-Fetch-Site`, when
    sent, is `same-origin`."""
    site = request.headers.get("sec-fetch-site")
    return request.headers.get("origin") == config.PUBLIC_URL and site in (None, "same-origin")


def _field(form: Any, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


def routes(provider: Provider) -> list[Route]:
    """`/login` and `/consent` over the provider's pool."""

    async def login_get(request: Request) -> Response:
        """GET `/login?tx=…`: 404 without a key, an open window or a live pending row; else
        a new CSRF (its digest on the row), the `tx` cookie and the form."""
        tx = request.query_params.get("tx")
        if config.fernet is None or not tx:
            return not_found()
        csrf = secrets.token_urlsafe(32)
        async with provider.pool().connection() as conn:
            ok = await store.login_open(conn) and await store.set_csrf(conn, tx, csrf)
        if not ok:
            return not_found()
        response = login_form(csrf)
        response.set_cookie(COOKIE, tx, path="/", secure=True, httponly=True, samesite="strict")
        return response

    async def login_post(request: Request) -> Response:
        """POST `/login`: window (else 404, nothing counted) → `count_attempt` (committed
        alone, before scrypt) → Origin / `Sec-Fetch-Site` → cookie, window, live pending (else
        404) → CSRF → `check_login` (event `login`) → `login_ok_at` + subject, 303 `/consent`.
        Any refusal: `login_failed()`."""
        if config.fernet is None:
            return not_found()
        ip = request.client and request.client.host
        async with provider.pool().connection() as conn:
            is_open = await store.login_open(conn)
            admitted = is_open and await login.count_attempt(conn, ip)
        if not is_open:
            return not_found()
        if not admitted or not same_origin(request):
            return login_failed()
        tx = request.cookies.get(COOKIE)
        if not tx:
            return not_found()
        form = await request.form()
        async with provider.pool().connection() as conn:
            pending = await store.login_open(conn) and await store.get_pending(conn, tx)
            if not pending:
                return not_found()
            csrf = store.digest(_field(form, "csrf"))
            if not hmac.compare_digest(csrf, pending["csrf_hash"] or ""):
                return login_failed()
            fields = (_field(form, name) for name in ("login", "password", "code"))
            subject = await login.check_login(conn, *fields, ip)
            await store.event(conn, "login", pending["client_id"], subject is not None, None, ip)
            if subject is None or not await store.set_login_ok(conn, tx, subject):
                return login_failed()
        return RedirectResponse("/consent", status_code=303, headers=HEADERS)

    async def consent_get(request: Request) -> Response:
        """GET `/consent`: 404 without a key, an open window or a live logged-in pending row
        (cookie `tx`); else a new CSRF (its digest replaces the login one) and the form."""
        tx = request.cookies.get(COOKIE)
        if config.fernet is None or not tx:
            return not_found()
        csrf = secrets.token_urlsafe(32)
        async with provider.pool().connection() as conn:
            view = await store.login_open(conn) and await store.consent_view(conn, tx)
            if view:
                await store.set_csrf(conn, tx, csrf)
        if not view:
            return not_found()
        return consent_form(view, csrf)

    async def consent_post(request: Request) -> Response:
        """POST `/consent`: Origin / `Sec-Fetch-Site` → cookie, window, live logged-in pending
        (else 404) → CSRF → consume the row; «Разрешить» with a requested `tg:*` checked →
        `provider.grant`, close the window; «Отмена» or nothing checked → `access_denied`. 303
        to the callback with `redirect_uri`, `state` from the DB. One transaction."""
        if config.fernet is None:
            return not_found()
        if not same_origin(request):
            return consent_failed()
        tx = request.cookies.get(COOKIE)
        if not tx:
            return not_found()
        form = await request.form()
        async with provider.pool().connection() as conn:
            pending = await store.login_open(conn) and await store.get_pending(conn, tx)
            if not pending or pending["login_ok_at"] is None:
                return not_found()
            csrf = store.digest(_field(form, "csrf"))
            if not hmac.compare_digest(csrf, pending["csrf_hash"] or ""):
                return consent_failed()
            pending = await store.take_pending(conn, tx)
            if pending is None:
                return not_found()
            params = pending["params"]
            checked = [s for s in form.getlist("scope") if s in TG_SCOPES and s in params["scopes"]]
            if _field(form, "action") == "allow" and checked:
                url = await provider.grant(conn, pending, checked)
                await store.close_login(conn)
            else:
                url = construct_redirect_uri(
                    params["redirect_uri"], error="access_denied", state=params["state"]
                )
        return RedirectResponse(url, status_code=303, headers=HEADERS)

    return [
        Route("/login", login_get, methods=["GET"]),
        Route("/login", login_post, methods=["POST"]),
        Route("/consent", consent_get, methods=["GET"]),
        Route("/consent", consent_post, methods=["POST"]),
    ]
