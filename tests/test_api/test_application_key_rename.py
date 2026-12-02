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
from src.shared.models.integration import ApplicationApiKeyRecord
from tests.service_app import app


@pytest_asyncio.fixture
async def rename_client(tmp_path: Path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "rename.db"))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    permissions: set[str] = {"applications.read_own", "applications.write_own", "applications.manage_own"}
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


async def _create_key(client, name: str = "Original") -> dict:
    response = await client.post("/api/v1/applications/app-rename/api-keys", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_rename_application_api_key_updates_name_and_list(rename_client):
    client, _, factory = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "Renamed key"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == key_id
    assert body["name"] == "Renamed key"

    listed = await client.get("/api/v1/applications/app-rename/api-keys")
    assert listed.status_code == 200, listed.text
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["id"] == key_id
    assert listed.json()["items"][0]["name"] == "Renamed key"

    async with factory() as session:
        record = await session.scalar(
            select(ApplicationApiKeyRecord).where(ApplicationApiKeyRecord.id == key_id)
        )
        audit = list(
            await session.scalars(
                select(AuditEventRecord).where(
                    AuditEventRecord.resource_type == "application_api_key",
                    AuditEventRecord.action == "application_api_key.renamed",
                    AuditEventRecord.resource_id == key_id,
                )
            )
        )
    assert record is not None
    assert record.name == "Renamed key"
    assert len(audit) == 1


@pytest.mark.asyncio
async def test_rename_application_api_key_rejects_empty_or_too_long_name(rename_client):
    client, _, _ = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    empty = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": ""},
    )
    assert empty.status_code == 422, empty.text

    too_long = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "a" * 101},
    )
    assert too_long.status_code == 422, too_long.text


@pytest.mark.asyncio
async def test_rename_application_api_key_missing_or_other_application_returns_404(rename_client):
    client, _, factory = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    missing = await client.patch(
        "/api/v1/applications/app-rename/api-keys/missing-key-id",
        json={"name": "New name"},
    )
    assert missing.status_code == 404, missing.text

    async with factory() as session:
        session.add(
            Application(
                id="app-other",
                slug="other-app",
                name="Other App",
                owner_user_id="user-1",
                environment="development",
                status="active",
            )
        )
        await session.commit()

    other = await client.patch(
        f"/api/v1/applications/app-other/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert other.status_code == 404, other.text


@pytest.mark.asyncio
async def test_rename_application_api_key_revoked_returns_409(rename_client):
    client, _, _ = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    revoked = await client.post(f"/api/v1/applications/app-rename/api-keys/{key_id}/revoke")
    assert revoked.status_code == 200, revoked.text

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert response.status_code == 409, response.text


@pytest.mark.asyncio
async def test_rename_application_api_key_read_only_user_returns_403(rename_client):
    client, permissions, _ = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    permissions.clear()
    permissions.add("applications.read_own")

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert response.status_code == 403, response.text
