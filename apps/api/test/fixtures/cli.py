from collections.abc import Iterator

import pytest

from nod.config import get_settings


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, test_db_url: str, tmp_path, engine) -> Iterator[None]:
    """Point get_settings() (used by CLI commands) at the test database."""
    monkeypatch.setenv("NOD_DATABASE_URL", test_db_url)
    monkeypatch.setenv("NOD_MIGRATIONS_DATABASE_URL", test_db_url)
    monkeypatch.setenv("NOD_LOG_DIR", str(tmp_path / "logs"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
