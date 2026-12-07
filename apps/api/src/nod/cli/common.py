from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from nod.config import get_settings
from nod.db.engine import make_engine, make_session_factory


@contextmanager
def db_session() -> Iterator[Session]:
    engine = make_engine(get_settings().database_url)
    try:
        with make_session_factory(engine)() as session:
            yield session
    finally:
        engine.dispose()
