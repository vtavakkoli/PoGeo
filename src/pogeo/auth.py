"""OAuth resource server for both the REST router and mounted stateless MCP."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass

import jwt
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pogeo.config import Settings


@dataclass(frozen=True)
class Principal:
    subject: str = ""
    tenant: str = ""
    scopes: tuple[str, ...] = ()
    human: bool = False


ANONYMOUS = Principal()
principal = ContextVar("principal", default=ANONYMOUS)


class BearerAuth:
    def __init__(self, app: ASGIApp, settings: Settings):
        self.app = app
        self.settings = settings
        self.keys = jwt.PyJWKClient(settings.oidc_jwks_url, timeout=5)

    def verify(self, token: str) -> Principal:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("Unsupported access token")
        key = self.keys.get_signing_key(header["kid"])
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.settings.oidc_audience,
            issuer=self.settings.oidc_issuer,
            options={"require": ["exp", "sub", "iss", "aud"]},
        )
        subject, tenant, scope = claims["sub"], claims.get("tenant_id", ""), claims.get("scope", "")
        if (
            not isinstance(subject, str)
            or not subject.strip()
            or not all(isinstance(v, str) and "\x00" not in v for v in (subject, tenant, scope))
        ):
            raise ValueError("Invalid identity")
        return Principal(
            subject, tenant, tuple(sorted(set(scope.split()))), claims.get("pogeo_human") is True
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in {"/health", "/ready"}:
            await self.app(scope, receive, send)
            return
        try:
            scheme, _, token = Headers(scope=scope).get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not token or len(token) > 16384:
                raise ValueError("Missing bearer")
            actor = await asyncio.to_thread(self.verify, token)
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError):
            await JSONResponse(
                {"detail": "Valid access token required"},
                401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        if "pogeo:read" not in actor.scopes:
            await JSONResponse({"detail": "pogeo:read required"}, 403)(scope, receive, send)
            return

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers.add_vary_header("Authorization")
            await send(message)

        marker = principal.set(actor)
        try:
            await self.app(scope, receive, private_send)
        finally:
            principal.reset(marker)
