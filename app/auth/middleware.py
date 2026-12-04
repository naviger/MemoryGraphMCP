from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from secrets import compare_digest
from typing import Literal

import anyio
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.requests import Request

from app.auth.browser_oidc import SESSION_COOKIE, BrowserOIDC
from app.auth.jwt import JWTClaims, JWTVerifier
from app.auth.project_access import serve_with_project_access
from app.domain.exceptions import AuthenticationError


class BearerTokenMiddleware:
    def __init__(
        self,
        app,
        verifier: JWTVerifier,
        protected_prefix: str = "/mcp",
        exempt_paths: set[str] | None = None,
        additional_prefixes: tuple[str, ...] = (),
        browser: BrowserOIDC | None = None,
        browser_prefix: str = "/api/review",
        project_claim: str | None = None,
        api_key_sha256: str | None = None,
        api_key_role: Literal["reader", "writer"] = "reader",
        api_key_projects: tuple[str, ...] = (),
        api_key_enrolled_projects: Callable[[], list[str]] | None = None,
    ) -> None:
        self.app = app
        self.verifier = verifier
        self.protected_prefix = protected_prefix.rstrip("/") or "/"
        self._protected_prefixes = (
            self.protected_prefix,
            *(prefix.rstrip("/") or "/" for prefix in additional_prefixes),
        )
        self.exempt_paths = exempt_paths or {
            "/healthz",
            "/readyz",
            "/docs",
            "/openapi.json",
            "/redoc",
        }
        self.browser = browser
        self.browser_prefix = browser_prefix
        self.project_claim = project_claim
        self.api_key_sha256 = api_key_sha256
        self.api_key_role = api_key_role
        self.api_key_projects = api_key_projects
        self.api_key_enrolled_projects = api_key_enrolled_projects

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        protected = any(
            prefix == "/" or path == prefix or path.startswith(f"{prefix}/")
            for prefix in self._protected_prefixes
        )
        if not protected or path in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin1"): value.decode("latin1") for key, value in scope.get("headers", [])
        }
        authorization = headers.get("authorization", "")
        if (
            not authorization
            and self.browser
            and (path == self.browser_prefix or path.startswith(f"{self.browser_prefix}/"))
        ):
            session_id = Request(scope).cookies.get(SESSION_COOKIE)
            if (
                session_id
                and scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                and (headers.get("origin") != self.browser.origin)
            ):
                await JSONResponse({"detail": "Invalid request origin"}, status_code=403)(
                    scope,
                    receive,
                    send,
                )
                return
            try:
                claims = await self.browser.claims(
                    session_id,
                    active=headers.get("x-memorygraph-activity") == "1",
                )
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(
                    scope,
                    receive,
                    send,
                )
                return
            if claims:
                scope.setdefault("state", {}).update(auth_claims=claims, browser_session=True)
                await self._authenticated(scope, receive, send)
                return
        if not authorization.lower().startswith("bearer "):
            await JSONResponse({"detail": "Missing bearer token"}, status_code=401)(
                scope, receive, send
            )
            return

        token = authorization.split(" ", 1)[1].strip()
        enrolled_projects: tuple[str, ...] = ()
        try:
            if token.startswith("mgmcp_"):
                claims = self._verify_api_key(token)
                if self.api_key_role == "writer" and self.api_key_enrolled_projects:
                    enrolled_projects = tuple(
                        await anyio.to_thread.run_sync(self.api_key_enrolled_projects)
                    )
            else:
                claims = await anyio.to_thread.run_sync(self.verifier.verify, token)
        except AuthenticationError as exc:
            await JSONResponse({"detail": str(exc)}, status_code=401)(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        state["auth_claims"] = claims.model_dump(mode="json")
        await self._authenticated(scope, receive, send, enrolled_projects)

    def _verify_api_key(self, token: str) -> JWTClaims:
        if not self.api_key_sha256 or not compare_digest(
            sha256(token.encode()).hexdigest(), self.api_key_sha256
        ):
            raise AuthenticationError("Invalid bearer token")
        # A deployment can use a custom project claim, including "roles".
        raw = (
            {"realm_access": {"roles": [self.api_key_role]}}
            if self.project_claim == "roles"
            else {"roles": [self.api_key_role]}
        )
        if self.project_claim:
            permission = "write" if self.api_key_role == "writer" else "read"
            raw[self.project_claim] = {project: permission for project in self.api_key_projects}
        return JWTClaims(sub="memorygraphmcp:api-key", raw=raw)

    async def _authenticated(self, scope, receive, send, enrolled_projects=()):
        if self.project_claim:
            await serve_with_project_access(
                self.app, scope, receive, send, self.project_claim, enrolled_projects,
            )
        else:
            await self.app(scope, receive, send)
