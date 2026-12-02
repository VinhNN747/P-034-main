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
async def application_tag_client(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tag_filter.db'}")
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


async def _create_application(client: AsyncClient, slug: str, name: str, **extra) -> dict:
    payload = {"slug": slug, "name": name, **extra}
    response = await client.post("/api/v1/applications", json=payload)
    assert response.status_code == 201
    return response.json()


@pytest.mark.asyncio
async def test_application_list_tag_returns_only_matching_applications(application_tag_client):
    client = application_tag_client
    await _create_application(client, "tag-alpha", "Tag Alpha", tags=["alpha", "shared"])
    await _create_application(client, "tag-beta", "Tag Beta", tags=["beta", "shared"])
    await _create_application(client, "tag-gamma", "Tag Gamma", tags=["alpha", "gamma"])

    response = await client.get("/api/v1/applications", params={"tag": "alpha"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [item["slug"] for item in body["items"]] == ["tag-alpha", "tag-gamma"]


@pytest.mark.asyncio
async def test_application_list_without_tag_keeps_current_result(application_tag_client):
    client = application_tag_client
    await _create_application(client, "no-tag-a", "No Tag A", tags=["alpha"])
    await _create_application(client, "no-tag-b", "No Tag B", tags=["beta"])
    await _create_application(client, "no-tag-c", "No Tag C")

    response = await client.get("/api/v1/applications", params={"page": 1, "page_size": 10})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert {item["slug"] for item in body["items"]} == {"no-tag-a", "no-tag-b", "no-tag-c"}


@pytest.mark.asyncio
async def test_application_list_tag_combines_with_other_filters_and_updates_total(application_tag_client):
    client = application_tag_client
    await _create_application(
        client,
        "combo-match",
        "Combo Match",
        environment="production",
        status="active",
        tags=["combo"],
    )
    await _create_application(
        client,
        "combo-tag-only",
        "Combo Tag Only",
        environment="development",
        status="active",
        tags=["combo"],
    )
    await _create_application(
        client,
        "combo-env-only",
        "Combo Env Only",
        environment="production",
        status="active",
        tags=["other"],
    )

    response = await client.get(
        "/api/v1/applications",
        params={"tag": "combo", "environment": "production", "status": "active"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["slug"] for item in body["items"]] == ["combo-match"]


@pytest.mark.asyncio
async def test_application_list_tag_without_match_returns_empty_list_and_zero_total(application_tag_client):
    client = application_tag_client
    await _create_application(client, "missing-tag-a", "Missing Tag A", tags=["alpha"])
    await _create_application(client, "missing-tag-b", "Missing Tag B", tags=["beta"])

    response = await client.get("/api/v1/applications", params={"tag": "does-not-exist"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 0
    assert body["items"] == []
