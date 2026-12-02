from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.backend.dtos.application_keys import ApplicationKeyCreate
from src.backend.services.application_key_service import ApplicationKeyService
from src.shared.database.base import Base
from src.shared.database.session import get_db
from src.shared.dependencies.auth import CurrentUser, get_current_user
from src.shared.models.audit import AuditEventRecord
from src.shared.models.core import Application
from src.shared.models.integration import ApplicationApiKeyRecord
from tests.service_app import app


@pytest_asyncio.fixture
async def revoke_all_client(tmp_path: Path):
    engine = create_async_engine("sqlite+aiosqlite:///" + str(tmp_path / "revoke_all.db"))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    permissions: set[str] = {"applications.read_own", "applications.manage_own"}
    async with factory() as session:
        session.add(
            Application(
                id="app-revoke-all",
                slug="revoke-all-app",
                name="Revoke All App",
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


async def _create_keys(client, names):
    ids = []
    for name in names:
        response = await client.post("/api/v1/applications/app-revoke-all/api-keys", json={"name": name})
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    return ids


@pytest.mark.asyncio
async def test_revoke_all_returns_count_and_revokes_active_keys(revoke_all_client):
    client, _, factory = revoke_all_client
    await _create_keys(client, ["First", "Second", "Third"])
    response = await client.post("/api/v1/applications/app-revoke-all/api-keys/revoke-all")
    assert response.status_code == 200, response.text
    assert response.json()["revoked_count"] == 3

    listed = await client.get("/api/v1/applications/app-revoke-all/api-keys", params={"page_size": 100})
    assert listed.status_code == 200
    assert listed.json()["total"] == 3
    assert all(item["revoked"] is True for item in listed.json()["items"])

    async with factory() as session:
        audit = list(
            await session.scalars(
                select(AuditEventRecord).where(
                    AuditEventRecord.resource_type == "application_api_key",
                    AuditEventRecord.action == "application_api_key.revoked",
                )
            )
        )
    assert len(audit) == 3


@pytest.mark.asyncio
async def test_revoke_all_preserves_existing_revoked_at(revoke_all_client):
    client, _, factory = revoke_all_client
    key_ids = await _create_keys(client, ["Existing", "Active"])
    existing = await client.post(f"/api/v1/applications/app-revoke-all/api-keys/{key_ids[0]}/revoke")
    assert existing.status_code == 200
    existing_revoked_at = existing.json()["revoked_at"]

    response = await client.post("/api/v1/applications/app-revoke-all/api-keys/revoke-all")
    assert response.status_code == 200, response.text
    assert response.json()["revoked_count"] == 1

    listed = await client.get("/api/v1/applications/app-revoke-all/api-keys", params={"page_size": 100})
    assert listed.status_code == 200
    by_id = {item["id"]: item for item in listed.json()["items"]}
    assert by_id[key_ids[0]]["revoked_at"] == existing_revoked_at
    assert by_id[key_ids[1]]["revoked"] is True


@pytest.mark.asyncio
async def test_revoke_all_without_active_keys_returns_zero(revoke_all_client):
    client, _, factory = revoke_all_client
    key_id = (await _create_keys(client, ["Only"]))[0]
    revoked = await client.post(f"/api/v1/applications/app-revoke-all/api-keys/{key_id}/revoke")
    assert revoked.status_code == 200

    response = await client.post("/api/v1/applications/app-revoke-all/api-keys/revoke-all")
    assert response.status_code == 200, response.text
    assert response.json()["revoked_count"] == 0

    async with factory() as session:
        audit = list(
            await session.scalars(
                select(AuditEventRecord).where(
                    AuditEventRecord.resource_type == "application_api_key",
                    AuditEventRecord.action == "application_api_key.revoked",
                )
            )
        )
    assert len(audit) == 1


@pytest.mark.asyncio
async def test_revoke_all_missing_or_other_users_application_returns_404(revoke_all_client):
    client, _, factory = revoke_all_client
    missing = await client.post("/api/v1/applications/app-missing/api-keys/revoke-all")
    assert missing.status_code == 404

    async with factory() as session:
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

    other = await client.post("/api/v1/applications/app-other/api-keys/revoke-all")
    assert other.status_code == 404


@pytest.mark.asyncio
async def test_revoke_all_read_only_user_returns_403(revoke_all_client):
    client, permissions, _ = revoke_all_client
    permissions.clear()
    permissions.add("applications.read_own")
    response = await client.post("/api/v1/applications/app-revoke-all/api-keys/revoke-all")
    assert response.status_code == 403
