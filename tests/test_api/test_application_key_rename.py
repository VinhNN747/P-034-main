from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.shared.database.base import Base
from src.shared.database.session import get_db
from src.shared.dependencies.auth import CurrentUser, get_current_user
from src.shared.models.audit import AuditEventRecord
from src.shared.models.core import Application
from tests.service_app import app


@pytest_asyncio.fixture
async def rename_client(tmp_path: Path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "rename.db"))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    permissions: set[str] = {"applications.write_own", "applications.manage_own"}
    async with factory() as session:
        session.add(
            Application(
                id="app-rename",
                slug="rename-app",
                name="Rename App",
                owner_user_id="user-1",
                environment="development",
                status="active",
            )
        )
        await session.commit()

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        return CurrentUser(
            id="user-1",
            email="user@example.com",
            roles=("owner",),
            permissions=frozenset(permissions),
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, permissions, factory
    app.dependency_overrides.clear()
    await engine.dispose()


async def _create_key(client, name: str = "Original name") -> dict:
    created = await client.post("/api/v1/applications/app-rename/api-keys", json={"name": name})
    assert created.status_code == 201, created.text
    return created.json()


@pytest.mark.asyncio
async def test_rename_key_returns_updated_key_and_list_shows_new_name(rename_client):
    client, _, factory = rename_client
    body = await _create_key(client)
    key_id = body["id"]

    renamed = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "Renamed key"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Renamed key"

    listed = await client.get("/api/v1/applications/app-rename/api-keys")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["name"] == "Renamed key"

    async with factory() as session:
        audit = list(
            await session.scalars(
                select(AuditEventRecord).where(
                    AuditEventRecord.resource_type == "application_api_key",
                    AuditEventRecord.action == "application_api_key.renamed",
                )
            )
        )
    assert len(audit) == 1


@pytest.mark.asyncio
async def test_rename_key_rejects_empty_or_too_long_name(rename_client):
    client, _, _ = rename_client
    body = await _create_key(client)
    key_id = body["id"]

    blank = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": ""},
    )
    assert blank.status_code == 422, blank.text

    too_long = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "k" * 101},
    )
    assert too_long.status_code == 422, too_long.text


@pytest.mark.asyncio
async def test_rename_key_missing_or_other_application_returns_404(rename_client):
    client, _, _ = rename_client
    body = await _create_key(client)
    key_id = body["id"]

    missing = await client.patch(
        "/api/v1/applications/app-rename/api-keys/missing-key-id",
        json={"name": "New name"},
    )
    assert missing.status_code == 404, missing.text

    other_app = await client.patch(
        f"/api/v1/applications/other-app/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert other_app.status_code == 404, other_app.text


@pytest.mark.asyncio
async def test_rename_revoked_key_returns_409(rename_client):
    client, _, _ = rename_client
    body = await _create_key(client)
    key_id = body["id"]

    revoked = await client.post(f"/api/v1/applications/app-rename/api-keys/{key_id}/revoke")
    assert revoked.status_code == 200, revoked.text

    renamed = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "After revoke"},
    )
    assert renamed.status_code == 409, renamed.text


@pytest.mark.asyncio
async def test_rename_key_requires_mutation_permission(rename_client):
    client, permissions, _ = rename_client
    body = await _create_key(client)
    key_id = body["id"]

    permissions.clear()
    permissions.add("applications.read_own")

    denied = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "Denied rename"},
    )
    assert denied.status_code == 403, denied.text
