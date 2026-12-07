from sqlalchemy import func, select

from nod.db.models import Suppression
from nod.domain import audit
from nod.domain.legal import suppression


def add(db, kind: str, value: str, reason: str = "unsubscribed"):
    return suppression.suppress(
        db, kind=kind, value=value, reason=reason, source="test", actor="system"
    )


def test_suppression_matches_case_spaces_and_subdomains(db) -> None:
    row = add(db, "domain", "brandco.example.com")
    hit = suppression.find_suppression(db, " Ana@EU.BrandCo.example.com ")
    assert hit == suppression.SuppressionHit("domain", row.id)
    assert suppression.find_suppression(db, "ana@brandco.example.com") is not None
    assert suppression.find_suppression(db, "ana@notbrandco.example.com") is None
    assert suppression.find_suppression(db, "ana@example.com") is None


def test_an_email_row_matches_only_that_exact_address(db) -> None:
    row = add(db, "email", " Ana@Firm.example.com ")
    assert row.value == "ana@firm.example.com"
    hit = suppression.find_suppression(db, "ANA@firm.example.com")
    assert hit == suppression.SuppressionHit("email", row.id)
    assert suppression.find_suppression(db, "bob@firm.example.com") is None
    assert suppression.find_suppression(db, "ana@eu.firm.example.com") is None


def test_opt_out_suppresses_email_and_domain_but_never_a_free_mail_domain(db) -> None:
    rows = suppression.suppress_opt_out(
        db, "Ana@Firm.example.com", reason="unsubscribed", source="link", actor="system"
    )
    assert sorted((row.kind, row.value) for row in rows) == [
        ("domain", "firm.example.com"),
        ("email", "ana@firm.example.com"),
    ]
    free = suppression.suppress_opt_out(
        db, "someone@outlook.com", reason="unsubscribed", source="link", actor="system"
    )
    assert [(row.kind, row.value) for row in free] == [("email", "someone@outlook.com")]
    assert suppression.find_suppression(db, "other@outlook.com") is None


def test_suppress_twice_keeps_one_row(db) -> None:
    first = add(db, "email", "ana@firm.example.com")
    second = add(db, "email", "ANA@firm.example.com ", reason="manual")
    assert second.id == first.id
    assert second.reason == "unsubscribed"
    assert db.scalar(select(func.count(Suppression.id))) == 1


def test_the_audit_holds_ids_only(db) -> None:
    row = add(db, "domain", "brandco.example.com")
    add(db, "domain", "brandco.example.com")
    events = audit.list_events(db, action="suppression.added").items
    assert len(events) == 1
    assert events[0].details == {
        "suppression_id": row.id,
        "kind": "domain",
        "reason": "unsubscribed",
        "source": "test",
    }
    assert "brandco" not in str(events[0].details)
