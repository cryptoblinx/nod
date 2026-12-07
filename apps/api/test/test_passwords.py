import pytest

from nod.domain.auth.passwords import (
    MIN_PASSWORD_LENGTH,
    WeakPasswordError,
    hash_password,
    verify_password,
    verify_password_or_dummy,
)


def test_hash_is_argon2id_and_verifies() -> None:
    hashed = hash_password("correct-horse-battery")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "correct-horse-battery")
    assert not verify_password(hashed, "correct-horse-batterz")


def test_garbage_hash_does_not_verify() -> None:
    assert verify_password("not-a-hash", "anything-at-all") is False


def test_length_boundary() -> None:
    with pytest.raises(WeakPasswordError):
        hash_password("x" * (MIN_PASSWORD_LENGTH - 1))
    assert hash_password("x" * MIN_PASSWORD_LENGTH).startswith("$argon2id$")


def test_dummy_verification_always_fails() -> None:
    assert verify_password_or_dummy(None, "correct-horse-battery") is False
    hashed = hash_password("correct-horse-battery")
    assert verify_password_or_dummy(hashed, "correct-horse-battery") is True
