from __future__ import annotations

import pytest

jwt = pytest.importorskip("jwt")

from app.auth.jwt import JWTVerifier
from app.config.settings import Settings


def test_verify_hs256_token() -> None:
    settings = Settings(
        _env_file=None, auth_required=False, jwt_secret_key="super-secret-key-for-testing-only",
        jwt_algorithm="HS256", jwt_audience="MemoryGraphMCP",
    )
    token = jwt.encode({"sub": "agent-1", "aud": "MemoryGraphMCP"}, "super-secret-key-for-testing-only", algorithm="HS256")

    claims = JWTVerifier(settings).verify(token)

    assert claims.subject == "agent-1"
    assert claims.audience == ["MemoryGraphMCP"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("role", "permission", "expected_writer"),
    [("reader", "read", None), ("writer", "write", "memorygraphmcp:api-key")],
)
@pytest.mark.parametrize("project_claim", ["mgmcp_projects", "roles", "realm_access"])
async def test_api_key_uses_configured_role_and_keeps_jwt_authentication(
    role, permission, expected_writer, project_claim
) -> None:
    from hashlib import sha256

    import httpx
    from starlette.responses import JSONResponse

    from app.auth.middleware import BearerTokenMiddleware
    from app.auth.permissions import writer_subject
    from app.auth.project_access import current_project_access

    async def endpoint(scope, receive, send):
        claims = scope["state"]["auth_claims"]
        access = current_project_access.get()
        await JSONResponse(
            {"writer": writer_subject(claims), "grants": access.grants}
        )(scope, receive, send)

    secret = "super-secret-key-for-testing-only"
    verifier = JWTVerifier(Settings(_env_file=None, jwt_secret_key=secret))
    key = "mgmcp_test-key"
    app = BearerTokenMiddleware(
        endpoint,
        verifier,
        project_claim=project_claim,
        api_key_role=role,
        api_key_sha256=sha256(key.encode()).hexdigest(),
        api_key_projects=("sextant",),
        api_key_enrolled_projects=lambda: ["new-project"],
    )
    jwt_claims = {"sub": "writer-1", "roles": ["writer"], "realm_access": {"roles": ["writer"]}}
    jwt_claims[project_claim] = {"sextant": "write"}
    jwt_token = jwt.encode(
        jwt_claims,
        secret,
        algorithm="HS256",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/mcp", headers={"Authorization": f"Bearer {key}"})
        grants = {"sextant": permission}
        if role == "writer":
            grants["new-project"] = "write"
        assert response.json() == {"writer": expected_writer, "grants": grants}

        response = await client.get("/mcp", headers={"Authorization": f"Bearer {jwt_token}"})
        assert response.json() == {"writer": "writer-1", "grants": {"sextant": "write"}}

        response = await client.get("/mcp", headers={"Authorization": "Bearer mgmcp_invalid"})
        assert response.status_code == 401
