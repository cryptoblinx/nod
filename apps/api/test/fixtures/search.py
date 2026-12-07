"""`search_contacts` for tests that arrange their data through the `db` session.

The real function opens its own short sessions (nothing is held open while a provider works), so
what the test arranged has to be committed first. The test session keeps working afterwards.
"""

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from nod.adapters.contacts import ContactProvider
from nod.db.engine import make_session_factory
from nod.domain.contacts_search import search_contacts as domain_search_contacts


def search_contacts(
    db: Session, provider: ContactProvider, now: datetime, **kwargs: Any
) -> dict[str, int]:
    db.commit()
    return domain_search_contacts(make_session_factory(db.get_bind()), provider, now, **kwargs)
