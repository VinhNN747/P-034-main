import pytest

from src.backend.main import app

UAT_ORIGIN = "https://uat.taskway.example"


def _cors_allow_origins() -> list[str]:
    for middleware in app.user_middleware:
        if middleware.cls.__name__ == "CORSMiddleware":
            return list(middleware.kwargs.get("allow_origins", []))
    return []


@pytest.mark.parametrize("origin", [UAT_ORIGIN, "http://localhost:3000"])
def test_admin_api_cors_allows_origin(origin):
    assert origin in _cors_allow_origins()
