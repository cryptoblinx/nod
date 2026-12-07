import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nod.api.app import create_app
from nod.api.spa import is_safe_relative


@pytest.fixture
def dist(app_settings):
    folder = app_settings.web_dist
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>nod</title>", encoding="utf-8")
    (folder / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (folder / "favicon.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8"
    )
    (folder.parent / "secret.txt").write_text("TOP SECRET", encoding="utf-8")
    return folder


@pytest.fixture
def spa_client(engine, app_settings, dist) -> Iterator[TestClient]:
    with TestClient(create_app(app_settings), base_url="https://testserver") as client:
        yield client


@pytest.fixture
def filesystem_guard(monkeypatch, app_settings) -> None:
    """Raise if Path.resolve or Path.is_file is called on anything outside dist.

    The check is lexical and runs before the real call, so a UNC path is refused here
    instead of opening an SMB connection during the test.
    """
    allowed = Path(app_settings.web_dist).resolve()

    def guard(name: str, real):
        def wrapper(self, *args, **kwargs):
            if not Path(os.path.normpath(self)).is_relative_to(allowed):
                raise AssertionError(f"Path.{name} called outside dist: {self!s}")
            return real(self, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(Path, "resolve", guard("resolve", Path.resolve))
    monkeypatch.setattr(Path, "is_file", guard("is_file", Path.is_file))


@pytest.mark.parametrize(
    "full_path",
    [
        "//srv/share/x",
        "\\\\srv\\share\\x",
        "\\\\?\\C:\\x",
        "C:/Windows/win.ini",
        "C:x",
        "/etc/passwd",
        "..\\secret.txt",
        "../secret.txt",
        "a/../../secret.txt",
        "a\x00b",
        "a\\b",
    ],
)
def test_unsafe_paths_are_rejected(full_path: str) -> None:
    assert is_safe_relative(full_path) is False


@pytest.mark.parametrize("full_path", ["", "settings", "assets/app.js", "favicon.svg", "a/b/c.txt"])
def test_plain_relative_paths_are_accepted(full_path: str) -> None:
    assert is_safe_relative(full_path) is True


def test_root_and_client_routes_get_index(spa_client) -> None:
    for path in ("/", "/settings", "/audit"):
        response = spa_client.get(path)
        assert response.status_code == 200
        assert "<title>nod</title>" in response.text
        assert response.headers["cache-control"] == "no-store"


def test_static_files_are_served(spa_client) -> None:
    script = spa_client.get("/assets/app.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert spa_client.get("/favicon.svg").status_code == 200


def test_unknown_api_path_is_a_json_404(spa_client) -> None:
    response = spa_client.get("/api/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not found."}


def test_path_traversal_never_leaves_dist(spa_client, filesystem_guard) -> None:
    response = spa_client.get("/..%2Fsecret.txt")
    assert response.status_code == 200
    assert "<title>nod</title>" in response.text
    assert "TOP SECRET" not in response.text


# TestClient resolves a raw leading "//" with urljoin (scheme-relative), which drops the host
# segment. The percent-encoded slashes unquote to the same scope path ("///srv/share/x").
@pytest.mark.parametrize(
    "request_path",
    [
        "/%2F%2Fsrv%2Fshare%2Fx",
        "/%5C%5Csrv%5Cshare%5Cx",
        "/..%5Csecret.txt",
        "/a/%2e%2e/%2e%2e/secret.txt",
        "/C:/Windows/win.ini",
        "/a%00b",
    ],
)
def test_unsafe_paths_get_index_without_touching_the_filesystem(
    spa_client, filesystem_guard, request_path: str
) -> None:
    response = spa_client.get(request_path)
    assert response.status_code == 200
    assert "<title>nod</title>" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_missing_build_returns_503_with_a_hint(client) -> None:
    response = client.get("/")
    assert response.status_code == 503
    assert "npm run build" in response.text


def test_security_headers_on_api_and_pages(spa_client) -> None:
    for path in ("/api/health", "/"):
        headers = spa_client.get(path).headers
        assert "default-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-frame-options"] == "DENY"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
