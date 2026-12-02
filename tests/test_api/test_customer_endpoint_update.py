"""PATCH /gateway/my-endpoints/{endpoint_id}: rename a customer endpoint's display name."""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from src.backend.main import app
from src.backend.routers import customer_endpoints as endpoints_router
from src.backend.services import customer_endpoint_service
from src.shared.config import Settings
from src.shared.database.base import Base
from src.shared.database.session import get_db
from src.shared.dependencies.auth import CurrentUser, get_current_user
from src.shared.models.gateway import Provider
from src.shared.services.credential_crypto import CredentialCrypto

PUBLIC = "https://8.8.8.8/v1"  # IP literal: no DNS, keeps the test offline


@pytest_asyncio.fixture
async def ctx(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rename.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    settings = Settings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        credential_encryption_key=Fernet.generate_key().decode(),
    )
    crypto = CredentialCrypto.from_settings(settings)
    state = SimpleNamespace(user="user-1", factory=factory, crypto=crypto, settings=settings)
    monkeypatch.setattr(customer_endpoint_service, "get_settings", lambda: state.settings)

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        return CurrentUser(
            id=state.user,
            email=f"{state.user}@example.com",
            roles=("owner",),
            permissions=frozenset({"model_pools.read_own", "model_pools.manage_own", "models.read_available"}),
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[endpoints_router._crypto] = lambda: crypto
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        state.client = client
        yield state
    app.dependency_overrides.clear()
    await engine.dispose()


async def _create_endpoint(ctx, display_name="GPU") -> str:
    created = await ctx.client.post(
        "/api/v1/gateway/my-endpoints", json={"display_name": display_name, "base_url": PUBLIC}
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


@pytest.mark.asyncio
async def test_patch_display_name_returns_200_and_keeps_models_and_key(ctx):
    endpoint_id = await _create_endpoint(ctx)
    before = await ctx.client.get(f"/api/v1/gateway/my-endpoints/{endpoint_id}")
    assert before.status_code == 200
    before_body = before.json()

    response = await ctx.client.patch(
        f"/api/v1/gateway/my-endpoints/{endpoint_id}", json={"display_name": "  Home GPU  "}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["display_name"] == "Home GPU"
    assert body["id"] == before_body["id"]
    assert body["base_url"] == before_body["base_url"]
    assert body["has_api_key"] == before_body["has_api_key"]
    assert body["key_last4"] == before_body["key_last4"]
    assert body["models"] == before_body["models"]
    assert body["status"] == before_body["status"]


@pytest.mark.asyncio
async def test_patch_rejects_blank_display_name(ctx):
    endpoint_id = await _create_endpoint(ctx)

    for display_name in ("", "   ", "\t\n"):
        response = await ctx.client.patch(
            f"/api/v1/gateway/my-endpoints/{endpoint_id}", json={"display_name": display_name}
        )
        assert response.status_code == 422, f"{display_name!r} -> {response.status_code}: {response.text}"


@pytest.mark.asyncio
async def test_patch_rejects_unsupported_fields(ctx):
    endpoint_id = await _create_endpoint(ctx)

    response = await ctx.client.patch(
        f"/api/v1/gateway/my-endpoints/{endpoint_id}",
        json={"display_name": "Renamed", "base_url": PUBLIC},
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_patch_missing_endpoint_returns_404(ctx):
    response = await ctx.client.patch(
        "/api/v1/gateway/my-endpoints/does-not-exist", json={"display_name": "Renamed"}
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_patch_other_users_endpoint_returns_404(ctx):
    endpoint_id = await _create_endpoint(ctx)

    ctx.user = "user-2"
    response = await ctx.client.patch(
        f"/api/v1/gateway/my-endpoints/{endpoint_id}", json={"display_name": "Renamed"}
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_patch_without_manage_permission_returns_403(ctx):
    endpoint_id = await _create_endpoint(ctx)

    ctx.user = "user-1"
    read_only = CurrentUser(
        id="user-1",
        email="user-1@example.com",
        roles=("owner",),
        permissions=frozenset({"model_pools.read_own", "models.read_available"}),
    )
    app.dependency_overrides[get_current_user] = lambda: read_only
    try:
        response = await ctx.client.patch(
            f"/api/v1/gateway/my-endpoints/{endpoint_id}", json={"display_name": "Renamed"}
        )
    finally:
        async def override_user():
            return CurrentUser(
                id=ctx.user,
                email=f"{ctx.user}@example.com",
                roles=("owner",),
                permissions=frozenset({"model_pools.read_own", "model_pools.manage_own", "models.read_available"}),
            )

        app.dependency_overrides[get_current_user] = override_user

    assert response.status_code == 403, response.text
