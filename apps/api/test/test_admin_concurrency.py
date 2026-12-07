import threading

from sqlalchemy import Engine, func, select

from nod.db.engine import make_session_factory
from nod.db.models.auth import User
from nod.domain.auth import users

PASSWORD = "correct-horse-battery"
HOLD_SECONDS = 0.5  # the second creator must still be waiting after this long
JOIN_SECONDS = 10


def test_second_admin_waits_for_the_first_commit_then_is_refused(engine: Engine) -> None:
    make = make_session_factory(engine)
    first, second = make(), make()
    outcome: dict[str, Exception | None] = {}

    def create_second() -> None:
        try:
            users.create_admin(second, "other", PASSWORD)
            second.commit()
            outcome["error"] = None
        except Exception as exc:
            second.rollback()
            outcome["error"] = exc

    worker = threading.Thread(target=create_second, daemon=True)
    try:
        users.create_admin(first, "admin", PASSWORD)
        worker.start()
        worker.join(HOLD_SECONDS)
        assert worker.is_alive(), "second admin was created while the first was uncommitted"
        first.commit()
        worker.join(JOIN_SECONDS)
        assert not worker.is_alive(), "second admin never finished after the first committed"
        assert isinstance(outcome.get("error"), users.AdminExistsError)
        with make() as check:
            assert check.scalar(select(func.count()).select_from(User)) == 1
    finally:
        # Roll back first so its locks release and the worker can finish before the TRUNCATE.
        first.rollback()
        worker.join(JOIN_SECONDS)
        first.close()
        second.close()
