"""argon2id password hashing."""

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD_LENGTH = 12
_hasher = PasswordHasher()
# Verified against when the username is unknown, so both paths take the same time.
_TIMING_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-real-credential")


class WeakPasswordError(ValueError):
    pass


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_password_or_dummy(stored_hash: str | None, password: str) -> bool:
    if stored_hash is None:
        verify_password(_TIMING_DUMMY_HASH, password)
        return False
    return verify_password(stored_hash, password)
