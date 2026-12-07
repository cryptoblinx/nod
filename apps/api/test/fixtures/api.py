from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from fixtures.auth import ADMIN_PASSWORD
from fixtures.pipeline import (
    BASE_URL,
    SETTINGS_ASSISTANT_NAME,
    SETTINGS_OWNER_NAME,
    SETTINGS_POSTAL_ADDRESS,
)
from nod.api.app import create_app
from nod.config import Settings


@pytest.fixture
def app_settings(test_db_url: str, tmp_path) -> Settings:
    return Settings(
        database_url=test_db_url,
        web_dist=tmp_path / "dist",
        log_dir=tmp_path / "logs",
        unsubscribe_base_url=BASE_URL,
        postal_address=SETTINGS_POSTAL_ADDRESS,
        assistant_name=SETTINGS_ASSISTANT_NAME,
        owner_name=SETTINGS_OWNER_NAME,
        _env_file=None,
    )


@pytest.fixture
def client(engine, app_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(app_settings), base_url="https://testserver") as test_client:
        yield test_client


@pytest.fixture
def signed_in(client: TestClient, admin_user) -> TestClient:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client
