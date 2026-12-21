"""FastAPI application factory."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException as FastAPIHTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from upw import settings
from upw.db import session_scope
from upw.paths import PACKAGE_DIR
from upw.web.common import LoginRequired, PasswordChangeRequired, SetupRequired, current_user, render, url
from upw.web.routes import account, admin, alerts, announcements, auth, channels

SESSION_COOKIE = "upw_session"


class SecureCookieMiddleware:
    """Add the Secure attribute to cookies only when the request arrived over HTTPS.

    The app is reachable both over plain HTTP on the LAN and over HTTPS through a reverse
    proxy; the scheme is resolved from X-Forwarded-Proto by uvicorn for trusted proxies.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("scheme") != "https":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = []
                for name, value in message.get("headers", []):
                    if name.lower() == b"set-cookie" and b"secure" not in value.lower():
                        value = value + b"; Secure"
                    headers.append((name, value))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# No inline scripts and no third-party code: only the OpenStreetMap tile server is contacted.
# Inline styles stay allowed for Leaflet and htmx, which set them at runtime.
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https://tile.openstreetmap.org",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = [
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
]


class SecurityHeadersMiddleware:
    """Add browser security headers to every response that does not set them already."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                headers += [(name, value) for name, value in SECURITY_HEADERS if name not in present]
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


def create_app(secret_key: str) -> FastAPI:
    app = FastAPI(title="Urban Project Watcher", docs_url=None, redoc_url=None, openapi_url=None)
    # Middleware added last runs first: SecureCookieMiddleware must wrap SessionMiddleware to
    # see (and mark as Secure) the session cookie that SessionMiddleware adds to the response.
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret_key,
        session_cookie=SESSION_COOKIE,
        max_age=30 * 24 * 3600,
        same_site="lax",
        https_only=False,
    )
    app.add_middleware(SecureCookieMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.mount("/static", StaticFiles(directory=str(PACKAGE_DIR / "web" / "static")), name="static")

    @app.get("/ping")
    def ping():
        return {"status": "OK"}

    for module in (auth, announcements, account, channels, alerts, admin):
        app.include_router(module.router)

    @app.exception_handler(SetupRequired)
    async def _setup(request: Request, _exc: SetupRequired):
        return RedirectResponse(url(request, "/setup"), status_code=303)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, _exc: LoginRequired):
        if request.url.path.startswith(url(request, "/api/")):
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        root = request.scope.get("root_path", "")
        path = request.url.path[len(root):] if root and request.url.path.startswith(root) else request.url.path
        if request.url.query:
            path += "?" + request.url.query
        target = "/login" if path in ("/", "") else f"/login?next={quote(path, safe='')}"
        return RedirectResponse(url(request, target), status_code=303)

    @app.exception_handler(PasswordChangeRequired)
    async def _password(request: Request, _exc: PasswordChangeRequired):
        return RedirectResponse(url(request, "/account/password"), status_code=303)

    @app.exception_handler(FastAPIHTTPException)
    async def _http_error(request: Request, exc: FastAPIHTTPException):
        if request.url.path.startswith(url(request, "/api/")):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        # The request's DB session was rolled back and closed: reload the user in a fresh one.
        if hasattr(request.state, "user"):
            del request.state.user
        with session_scope() as db:
            user = current_user(request, db)
            return render(request, "error.html", {"status": exc.status_code}, user, status_code=exc.status_code)

    return app


def build_asgi_app(secret_key: str) -> ASGIApp:
    """Mount the app under the configured URL base (sub-path), if any."""
    app = create_app(secret_key)
    base = settings.url_base()
    if not base:
        return app
    from starlette.applications import Starlette
    from starlette.routing import Mount, Route

    async def to_base(request: Request):
        return RedirectResponse(f"{base}/", status_code=307)

    return Starlette(routes=[Route("/", to_base), Mount(base, app=app)])
