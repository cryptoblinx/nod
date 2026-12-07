from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from nod.adapters.calls import CallRecorder
from nod.adapters.verifier import build_verifier
from nod.api.public_host import install_public_host_guard, panel_hosts
from nod.api.routes import (
    audit,
    auth,
    autonomy,
    campaigns,
    contacts,
    control,
    imports,
    lessons,
    mailboxes,
    messages,
    results,
    review,
    suppression,
    system,
    test_leads,
    unsubscribe,
)
from nod.api.security import install_security_headers
from nod.api.spa import mount_spa
from nod.config import Settings
from nod.db.engine import make_engine, make_session_factory
from nod.domain import operator
from nod.domain.auth.rate_limit import LoginRateLimiter

ROUTERS = (
    system.router,
    auth.router,
    control.router,
    audit.router,
    review.router,
    messages.router,
    autonomy.router,
    lessons.router,
    contacts.router,
    campaigns.router,
    mailboxes.router,
    imports.router,
    suppression.router,
    results.router,
    test_leads.router,
    unsubscribe.router,
)


def create_app(settings: Settings) -> FastAPI:
    operator.configure(settings)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="nod", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.verifier = build_verifier(settings)
    app.state.recorder = CallRecorder(session_factory)
    app.state.login_limiter = LoginRateLimiter(settings.login_attempts_per_minute)
    for router in ROUTERS:
        app.include_router(router)
    # Guard first, headers second: the later middleware is the outer one, so a 404 from the guard
    # still carries the security headers.
    install_public_host_guard(app, settings.public_host, panel_hosts(settings))
    install_security_headers(app)
    mount_spa(app, settings.web_dist)  # last: its catch-all route must come after the API
    return app
