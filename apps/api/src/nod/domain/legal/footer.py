"""The commercial footer: sender, postal address and a one-click unsubscribe link."""

import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.db.models import Footer
from nod.domain.legal.postal import is_placeholder

REQUIRED_PLACEHOLDERS = ("{company}", "{postal_address}", "{unsubscribe_url}")
PLACEHOLDER = re.compile("|".join(re.escape(name) for name in REQUIRED_PLACEHOLDERS))


class FooterError(ValueError):
    pass


WORD = re.compile(r"[^\W\d_]{3,}")


SENTENCE_END = re.compile(r"[.!?]\s|[.!?]$|\}")
LINK = "{unsubscribe_url}"


def unsubscribe_line_has_words(body: str) -> bool:
    """The sentence holding the unsubscribe link says, in words, what the link is for.

    Only the words right before the link (back to the previous sentence end or placeholder) or
    right after it count: a bare link, alone or after the address, is how the opt-out sentence
    got lost once.
    """
    for line in body.splitlines():
        if LINK not in line:
            continue
        before, _, after = line.partition(LINK)
        cuts = [match.end() for match in SENTENCE_END.finditer(before)]
        lead_in = before[cuts[-1] :] if cuts else before
        tail = SENTENCE_END.split(after, maxsplit=1)[0]
        if WORD.search(lead_in) or WORD.search(tail):
            return True
    return False


def current_footer(db: Session, now: datetime) -> Footer | None:
    """The highest version already in force at `now`."""
    return db.scalars(
        select(Footer).where(Footer.effective_from <= now).order_by(Footer.version.desc()).limit(1)
    ).first()


def unsubscribe_url(base_url: str, token: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        raise FooterError("the public base URL is empty, so there is no unsubscribe link")
    return f"{base}/u/{token}"


def render_footer(footer: Footer, *, unsubscribe_url: str) -> str:
    missing = [name for name in REQUIRED_PLACEHOLDERS if name not in footer.body]
    if missing:
        raise FooterError(f"footer version {footer.version} lacks {', '.join(missing)}")
    if is_placeholder(footer.postal_address):
        raise FooterError(f"footer version {footer.version} has no real postal address")
    if not unsubscribe_url.strip():
        raise FooterError("the unsubscribe link is empty")
    values = {
        "{company}": footer.company,
        "{postal_address}": footer.postal_address,
        "{unsubscribe_url}": unsubscribe_url,
    }
    # One pass, so a value that happens to contain a placeholder is never expanded again.
    return PLACEHOLDER.sub(lambda match: values[match.group(0)], footer.body)


def footer_for_contact(footer: Footer, *, token: str, base_url: str) -> str:
    return render_footer(footer, unsubscribe_url=unsubscribe_url(base_url, token))
