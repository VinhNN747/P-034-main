from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.shared.database.base import Base
from src.shared.database.session import get_db
from src.shared.dependencies.auth import CurrentUser, get_current_user
from tests.service_app import app


@pytest_asyncio.fixture
async def application_client(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'name_validation.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def override_db():
        async with factory() as session:
            yield session

    async def override_user():
        return CurrentUser(
            id="user-1",
            email="user@example.com",
            roles=("owner",),
            permissions=frozenset({"applications.read_own", "applications.write_own"}),
        )

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_application_rejects_empty_name(application_client):
    response = await application_client.post(
        "/api/v1/applications",
        json={"slug": "empty-name", "name": ""},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_application_rejects_whitespace_only_name(application_client):
    response = await application_client.post(
        "/api/v1/applications",
        json={"slug": "blank-name", "name": "   "},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_application_still_accepts_valid_name(application_client):
    response = await application_client.post(
        "/api/v1/applications",
        json={"slug": "valid-name", "name": "Valid App"},
    )

    assert response.status_code == 201
    assert response.json()["name"] == "Valid App"


@pytest.mark.asyncio
async def test_existing_application_is_not_affected(application_client):
    created = await application_client.post(
        "/api/v1/applications",
        json={"slug": "existing-app", "name": "Existing App"},
    )
    assert created.status_code == 201
    application_id = created.json()["id"]

    fetched = await application_client.get(f"/api/v1/applications/{application_id}")

    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Existing App"
    assert fetched.json()["slug"] == "existing-app"
