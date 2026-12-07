import pytest

from nod.db.models.auth import User
from nod.domain.auth import users

ADMIN_PASSWORD = "correct-horse-battery"


@pytest.fixture
def admin_user(db) -> User:
    user = users.create_admin(db, "admin", ADMIN_PASSWORD)
    db.commit()
    return user
