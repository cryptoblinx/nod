"""The public unsubscribe pages (RFC 8058): no session, so no CSRF either.

A GET only shows a confirm button and changes nothing: corporate link scanners open every link of
an incoming mail, and a scanner must never unsubscribe anyone. The POST unsubscribes,
whether it comes from the button (empty or form body) or from a mail client's one-click
(`List-Unsubscribe=One-Click`); the body is never read, and repeating it changes nothing.

The token in the URL is the credential. A token of the wrong shape never reaches the database,
and no page shows the address or the name; the confirm page carries the token only in its form
action.
"""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from nod import clock
from nod.api.deps import DbSession
from nod.domain.legal.unsubscribe import TOKEN_PATTERN, token_exists, unsubscribe

router = APIRouter(tags=["unsubscribe"])

NO_STORE = {"Cache-Control": "no-store"}
PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<meta name="robots" content="noindex">'
    "<title>Unsubscribe</title></head><body><p>{message}</p></body></html>"
)
CONFIRM = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<meta name="robots" content="noindex">'
    "<title>Unsubscribe</title></head><body>"
    "<p>Confirm that you no longer want to receive emails from us.</p>"
    '<form method="post" action="/u/{token}"><button type="submit">Unsubscribe</button></form>'
    "</body></html>"
)
DONE = PAGE.format(message="You have been unsubscribed. You will not receive more emails from us.")
INVALID = PAGE.format(message="This link is not valid.")


def _invalid() -> HTMLResponse:
    return HTMLResponse(INVALID, status_code=404, headers=NO_STORE)


def _handle(token: str, db: DbSession) -> HTMLResponse:
    if not TOKEN_PATTERN.fullmatch(token):
        return _invalid()
    if not unsubscribe(db, token, clock.now()):
        return _invalid()
    db.commit()
    return HTMLResponse(DONE, headers=NO_STORE)


@router.get("/u/{token}", response_class=HTMLResponse)
def unsubscribe_confirm(token: str, db: DbSession) -> HTMLResponse:
    """Read-only: the token is checked, nothing is written."""
    if not TOKEN_PATTERN.fullmatch(token) or not token_exists(db, token):
        return _invalid()
    # The token matches [A-Za-z0-9_-]{43}, so it is safe inside the attribute.
    return HTMLResponse(CONFIRM.format(token=token), headers=NO_STORE)


@router.post("/u/{token}", response_class=HTMLResponse)
def unsubscribe_post(token: str, db: DbSession) -> HTMLResponse:
    return _handle(token, db)
