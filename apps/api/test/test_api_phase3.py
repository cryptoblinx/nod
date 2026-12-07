"""The list of what live needs for a mailbox. (The test leads are in test_test_leads.py.)"""

import json

from sqlalchemy import text

LISTED = "owner@test.example.com"


# --- what live needs ----------------------------------------------------------------------------


def _checks(signed_in, mailbox_id: int) -> dict[str, dict]:
    response = signed_in.get(f"/api/mailboxes/{mailbox_id}/live-check")
    assert response.status_code == 200
    return {row["code"]: row for row in response.json()}


def test_the_live_check_lists_every_piece_without_values(api_world, signed_in) -> None:
    checks = _checks(signed_in, api_world.mailbox.id)

    assert list(checks) == [
        "demo",
        "unsubscribe_link",
        "postal_address",
        "owner",
        "assistant",
        "gate",
        "provider",
        "footer",
    ]
    assert checks["demo"]["status"] == "ok"
    assert checks["owner"]["status"] == "ok"
    assert checks["unsubscribe_link"]["status"] == "ok"
    assert checks["postal_address"]["status"] == "ok"
    assert checks["assistant"]["status"] == "ok"
    assert checks["gate"]["status"] == "missing"
    assert checks["provider"]["status"] == "missing"
    assert checks["footer"]["status"] == "ok"
    texts = " ".join(row["text"] for row in checks.values())
    assert "Miami" not in texts  # the configured address is never shown
    assert "Ada Test" not in texts


def test_the_live_check_says_test_addresses_only_and_a_bad_footer(
    api_world, signed_in, settings_microsoft
) -> None:
    signed_in.app.state.settings = settings_microsoft.model_copy(
        update={"test_recipients": (LISTED,)}
    )
    api_world.db.execute(text("UPDATE outreach.footers SET postal_address = '46009'"))
    api_world.db.commit()

    checks = _checks(signed_in, api_world.mailbox.id)

    assert checks["gate"]["status"] == "warning"
    assert "NOD_TEST_RECIPIENTS" in checks["gate"]["text"]
    assert checks["provider"]["status"] == "ok"
    assert checks["footer"]["status"] == "missing"


def test_the_live_check_of_an_unknown_mailbox_is_404(api_world, signed_in) -> None:
    assert signed_in.get("/api/mailboxes/999/live-check").status_code == 404


# --- the SMTP provider -----------------------------------------------------------------------


def test_an_smtp_mailbox_missing_from_the_credentials_file_fails_the_live_check(
    api_world, signed_in, tmp_path
) -> None:
    logins = tmp_path / "logins.json"
    logins.write_text('{"someone.else@send.example.com": {"password": "pw-1"}}', encoding="utf-8")
    base = signed_in.app.state.settings
    signed_in.app.state.settings = base.model_copy(
        update={
            "mail_provider": "smtp",
            "mail_smtp_host": "smtp.send.example.com",
            "mail_credentials_file": logins,
        }
    )

    provider = _checks(signed_in, api_world.mailbox.id)["provider"]

    assert provider["status"] == "missing"
    assert api_world.mailbox.address in provider["text"]
    assert "pw-1" not in provider["text"]

    logins.write_text(
        json.dumps({api_world.mailbox.address.upper(): {"password": "pw-2"}}), encoding="utf-8"
    )
    provider = _checks(signed_in, api_world.mailbox.id)["provider"]
    assert provider["status"] == "ok"
