"""The credentials file of the SMTP provider: one login per mailbox address."""

import json
from pathlib import Path

import pytest

from nod.adapters.mail_credentials import MailLogin, load_credentials

SECRET = "pw-never-shown-0451"


def _write(path: Path, body: object) -> Path:
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_each_address_gets_a_login_and_the_username_defaults_to_the_address(
    tmp_path: Path,
) -> None:
    path = _write(
        tmp_path / "mail.json",
        {
            "Sender@Send.Example.com": {"password": SECRET},
            "other@send.example.com": {"password": "second", "username": "smtp-user"},
        },
    )

    logins = load_credentials(path)

    assert set(logins) == {"sender@send.example.com", "other@send.example.com"}
    first = logins["sender@send.example.com"]
    assert isinstance(first, MailLogin)
    assert first.username == "Sender@Send.Example.com"
    assert first.password.get_secret_value() == SECRET
    assert logins["other@send.example.com"].username == "smtp-user"


def test_the_password_is_not_in_repr_or_str(tmp_path: Path) -> None:
    login = load_credentials(_write(tmp_path / "m.json", {"a@b.example": {"password": SECRET}}))
    assert SECRET not in repr(login) + str(login)


@pytest.mark.parametrize(
    "body",
    [
        "not json at all {",
        ["a@b.example"],
        {"a@b.example": "just-a-string"},
        {"a@b.example": {"username": "x"}},
        {"a@b.example": {"password": ""}},
        {"a@b.example": {"password": 12}},
        {"a@b.example": {"password": SECRET, "username": 5}},
    ],
)
def test_a_bad_file_is_a_value_error_naming_the_path_never_the_password(
    tmp_path: Path, body: object
) -> None:
    path = tmp_path / "mail.json"
    path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")

    with pytest.raises(ValueError) as caught:
        load_credentials(path)

    assert str(path) in str(caught.value)
    assert SECRET not in str(caught.value)
    if isinstance(body, dict):
        assert "a@b.example" in str(caught.value)
