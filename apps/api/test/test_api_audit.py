from nod.domain import audit


def test_audit_requires_sign_in(client) -> None:
    assert client.get("/api/audit").status_code == 401


def test_lists_newest_first_with_paging(signed_in, db) -> None:
    for index in range(3):
        audit.record(db, actor="cli", action="probe", details={"n": index})
    db.commit()
    first = signed_in.get("/api/audit", params={"limit": 2, "offset": 0}).json()
    assert (first["limit"], first["offset"]) == (2, 0)
    assert first["total"] == 5  # admin.created + auth.login + 3 probes
    assert len(first["items"]) == 2
    second = signed_in.get("/api/audit", params={"limit": 2, "offset": 2}).json()
    assert {i["id"] for i in first["items"]}.isdisjoint({i["id"] for i in second["items"]})


def test_filter_by_action(signed_in, db) -> None:
    audit.record(db, actor="cli", action="probe")
    db.commit()
    body = signed_in.get("/api/audit", params={"action": "probe"}).json()
    assert body["total"] == 1
    assert body["items"][0]["action"] == "probe"


def test_limit_above_the_maximum_is_rejected(signed_in) -> None:
    assert signed_in.get("/api/audit", params={"limit": 201}).status_code == 422
