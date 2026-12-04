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
        session.add(
            Application(
                id="app-other",
                slug="other-app",
                name="Other App",
                owner_user_id="user-2",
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


async def _create_key(client: AsyncClient, name: str = "Original") -> dict:
    response = await client.post("/api/v1/applications/app-rename/api-keys", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


async def _revoke_key(client: AsyncClient, key_id: str) -> None:
    response = await client.post(f"/api/v1/applications/app-rename/api-keys/{key_id}/revoke")
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_rename_valid_key_returns_updated_key_and_list_shows_new_name(rename_client):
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
    items = {item["id"]: item for item in listed.json()["items"]}
    assert items[key_id]["name"] == "Renamed key"

    async with factory() as session:
        record = await session.get(ApplicationApiKeyRecord, key_id)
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
async def test_rename_empty_name_returns_422(rename_client):
    client, _, _ = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": ""},
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_rename_name_longer_than_100_chars_returns_422(rename_client):
    client, _, _ = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "x" * 101},
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_rename_missing_key_returns_404(rename_client):
    client, _, _ = rename_client
    await _create_key(client)

    response = await client.patch(
        "/api/v1/applications/app-rename/api-keys/missing-key-id",
        json={"name": "New name"},
    )
    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_rename_key_from_other_application_returns_404(rename_client):
    client, _, factory = rename_client
    created = await _create_key(client)
    key_id = created["id"]

    response = await client.patch(
        f"/api/v1/applications/app-other/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert response.status_code == 404, response.text

    async with factory() as session:
        record = await session.get(ApplicationApiKeyRecord, key_id)
    assert record is not None
    assert record.name == created["name"]


@pytest.mark.asyncio
async def test_rename_revoked_key_returns_409(rename_client):
    client, _, factory = rename_client
    created = await _create_key(client)
    key_id = created["id"]
    await _revoke_key(client, key_id)

    response = await client.patch(
        f"/api/v1/applications/app-rename/api-keys/{key_id}",
        json={"name": "New name"},
    )
    assert response.status_code == 409, response.text

    async with factory() as session:
        record = await session.get(ApplicationApiKeyRecord, key_id)
    assert record is not None
    assert record.name == created["name"]


@pytest.mark.asyncio
async def test_rename_with_read_only_permission_returns_403(rename_client):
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
