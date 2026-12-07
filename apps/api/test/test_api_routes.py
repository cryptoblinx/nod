from collections.abc import Iterator

from fastapi.routing import APIRoute

from nod.api.app import create_app
from nod.api.deps import require_auth

PUBLIC = {
    ("GET", "/api/health"),
    ("POST", "/api/auth/login"),
    ("GET", "/u/{token}"),
    ("POST", "/u/{token}"),
}
# The built web app's catch-all: static files and index.html, no data.
STATIC_CATCH_ALL = ("GET", "/{full_path:path}")


def _depends_on_auth(dependant) -> bool:
    return any(sub.call is require_auth or _depends_on_auth(sub) for sub in dependant.dependencies)


def _api_routes(routes, prefix: str = "") -> Iterator[tuple[str, APIRoute]]:
    """Every APIRoute with its full path, also those FastAPI keeps inside an included router."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route
        elif hasattr(route, "original_router"):  # an included router (FastAPI >= 0.143)
            yield from _api_routes(
                route.original_router.routes, prefix + route.include_context.prefix
            )


def test_only_health_login_and_unsubscribe_are_public(app_settings) -> None:
    app = create_app(app_settings)
    seen = set()
    for path, route in _api_routes(app.routes):
        for method in route.methods:
            seen.add((method, path))
            if (method, path) in PUBLIC or (method, path) == STATIC_CATCH_ALL:
                continue
            assert _depends_on_auth(route.dependant), f"{method} {path} is public"
    assert PUBLIC <= seen  # the walk really reached the routers
    assert ("GET", "/api/review") in seen
