import pytest
from sqlalchemy import func, select

from nod.db.models import AuditEvent, Suppression
from nod.domain.legal.suppression import suppress


def _rows(db) -> set[tuple[str, str, str, str | None]]:
    db.rollback()
    return {
        (row.kind, row.value, row.reason, row.source) for row in db.scalars(select(Suppression))
    }


def test_suppression_needs_sign_in_and_csrf(client, admin_user) -> None:
    assert client.get("/api/suppression").status_code == 401
    assert client.post("/api/suppression", json={"value": "a@b.example.com"}).status_code == 401
    assert client.post("/api/suppression/import", json={"text": "a.example.com"}).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    assert client.post("/api/suppression", json={"value": "a@b.example.com"}).status_code == 403
    assert client.post("/api/suppression/import", json={"text": "a.example.com"}).status_code == 403
    assert client.get("/api/suppression").status_code == 200


def test_a_value_with_an_at_is_an_email_and_without_one_a_domain(signed_in, db) -> None:
    email = signed_in.post("/api/suppression", json={"value": "  Ana@Brandco.Example.com "})
    domain = signed_in.post("/api/suppression", json={"value": " Rival.Example.com"})

    assert email.status_code == domain.status_code == 200
    assert (email.json()["kind"], email.json()["value"]) == ("email", "ana@brandco.example.com")
    assert (domain.json()["kind"], domain.json()["value"]) == ("domain", "rival.example.com")
    assert _rows(db) == {
        ("email", "ana@brandco.example.com", "manual", "web"),
        ("domain", "rival.example.com", "manual", "web"),
    }
    again = signed_in.post("/api/suppression", json={"value": "ana@brandco.example.com"})
    assert again.json()["id"] == email.json()["id"]
    assert len(_rows(db)) == 2


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "@brandco.example.com",
        "ana@",
        "a b@brandco.example.com",
        "nodots",
        "a@b@c.com",
        "x" * 330,
    ],
)
def test_a_value_that_is_neither_email_nor_domain_is_422(signed_in, db, value) -> None:
    assert signed_in.post("/api/suppression", json={"value": value}).status_code == 422
    assert _rows(db) == set()


def test_suppression_import_counts_and_keeps_values_out_of_the_audit(signed_in, db) -> None:
    suppress(
        db,
        kind="email",
        value="old@brandco.example.com",
        reason="unsubscribed",
        source="t",
        actor="t",
    )
    db.commit()
    text = "\n".join(
        [
            "old@brandco.example.com",  # already there
            "  New@Brandco.Example.com  ",
            "",
            "rival.example.com",
            "RIVAL.example.com",  # repeated in the same file
            "not an address",
            "@bad.example.com",
            "x" * 400,
            "",
        ]
    )

    response = signed_in.post("/api/suppression/import", json={"text": text})

    assert response.status_code == 200
    assert response.json() == {"added": 2, "existing": 2, "invalid": 3}
    assert _rows(db) == {
        ("email", "old@brandco.example.com", "unsubscribed", "t"),
        ("email", "new@brandco.example.com", "manual", "web"),
        ("domain", "rival.example.com", "manual", "web"),
    }
    events = db.scalars(select(AuditEvent).where(AuditEvent.action.like("suppression.%"))).all()
    assert any(event.details.get("added") == 2 for event in events)  # the summary row
    dump = " ".join(f"{e.action} {e.actor} {e.entity} {e.entity_id} {e.details}" for e in events)
    for value in ("brandco", "rival", "example.com", "not an address", "bad"):
        assert value not in dump
    summary = next(e for e in events if e.action == "suppression.imported")
    assert summary.details == {"added": 2, "existing": 2, "invalid": 3}
    assert summary.actor == "user:admin"


def test_import_accepts_windows_line_endings_and_blank_input(signed_in, db) -> None:
    crlf = signed_in.post(
        "/api/suppression/import", json={"text": "a.example.com\r\nb.example.com\r\n"}
    )
    blank = signed_in.post("/api/suppression/import", json={"text": " \n\n  "})

    assert crlf.json() == {"added": 2, "existing": 0, "invalid": 0}
    assert blank.json() == {"added": 0, "existing": 0, "invalid": 0}


def test_import_takes_5000_lines_and_refuses_more(signed_in, db) -> None:
    limit = "\n".join(f"d{i}.example.com" for i in range(5000))
    beyond = limit + "\nextra.example.com"

    refused = signed_in.post("/api/suppression/import", json={"text": beyond})
    assert refused.status_code == 422
    assert _rows(db) == set()
    accepted = signed_in.post("/api/suppression/import", json={"text": limit})

    assert accepted.status_code == 200
    assert accepted.json() == {"added": 5000, "existing": 0, "invalid": 0}


def test_import_bad_bodies_are_422(signed_in) -> None:
    assert (
        signed_in.post("/api/suppression/import", json={"text": "a\x00b.example.com"}).status_code
        == 422
    )
    assert signed_in.post("/api/suppression/import", json={}).status_code == 422
    assert (
        signed_in.post("/api/suppression", json={"value": "a\x00b.example.com"}).status_code == 422
    )
    assert signed_in.post("/api/suppression", json={}).status_code == 422


def test_suppression_search_finds_by_fragment(signed_in, db) -> None:
    for value, kind in (
        ("ana@brandco.example.com", "email"),
        ("brandco.example.com", "domain"),
        ("rival.example.org", "domain"),
        ("100%_sure.example.net", "domain"),
    ):
        suppress(db, kind=kind, value=value, reason="manual", source="t", actor="t")
    db.commit()

    found = signed_in.get("/api/suppression", params={"q": "BrandCo"}).json()
    everything = signed_in.get("/api/suppression").json()
    wildcard = signed_in.get("/api/suppression", params={"q": "%"}).json()
    none = signed_in.get("/api/suppression", params={"q": "zzz"}).json()
    paged = signed_in.get("/api/suppression", params={"limit": 1, "offset": 1}).json()

    assert [row["value"] for row in found["items"]] == [
        "brandco.example.com",
        "ana@brandco.example.com",
    ]
    assert found["total"] == 2
    assert (everything["total"], len(everything["items"])) == (4, 4)
    assert set(found["items"][0]) == {"id", "kind", "value", "reason", "source", "created_at"}
    assert [row["value"] for row in wildcard["items"]] == ["100%_sure.example.net"]  # literal %
    assert (none["total"], none["items"]) == (0, [])
    assert (paged["total"], len(paged["items"])) == (4, 1)
    assert (paged["limit"], paged["offset"]) == (1, 1)


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"q": "a\x00b"}, {"q": "x" * 321}]
)
def test_suppression_search_bad_query_is_422(signed_in, params) -> None:
    assert signed_in.get("/api/suppression", params=params).status_code == 422


def test_a_manual_add_is_audited_with_ids_only(signed_in, db) -> None:
    created = signed_in.post("/api/suppression", json={"value": "ana@brandco.example.com"}).json()

    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "suppression.added")).one()
    assert event.actor == "user:admin"
    assert event.entity_id == str(created["id"])
    assert "brandco" not in str(event.details)
    assert db.scalar(select(func.count(Suppression.id))) == 1
