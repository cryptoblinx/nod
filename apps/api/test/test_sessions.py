from datetime import timedelta

from nod.domain.auth import sessions

IDLE = timedelta(hours=12)


def test_only_the_token_hash_is_stored(db, admin_user) -> None:
    issued = sessions.issue(db, admin_user)
    db.commit()
    assert issued.session.token_hash == sessions.hash_token(issued.token)
    assert issued.token not in issued.session.token_hash
    assert len(issued.session.token_hash) == 64
    assert sessions.resolve(db, issued.token, IDLE) is not None


def test_missing_or_unknown_token_resolves_to_none(db, admin_user) -> None:
    assert sessions.resolve(db, None, IDLE) is None
    assert sessions.resolve(db, "", IDLE) is None
    assert sessions.resolve(db, "not-a-real-token", IDLE) is None


def test_idle_boundary_and_no_resurrection(db, admin_user, frozen_clock) -> None:
    issued = sessions.issue(db, admin_user)
    db.commit()
    frozen_clock.advance(timedelta(hours=11, minutes=59))
    assert sessions.resolve(db, issued.token, IDLE) is not None  # touches last_seen_at
    db.commit()
    frozen_clock.advance(timedelta(hours=12, minutes=1))
    assert sessions.resolve(db, issued.token, IDLE) is None
    db.commit()
    frozen_clock.advance(timedelta(hours=-12))
    assert sessions.resolve(db, issued.token, IDLE) is None


def test_each_resolve_slides_the_idle_window(db, admin_user, frozen_clock) -> None:
    issued = sessions.issue(db, admin_user)
    db.commit()
    frozen_clock.advance(timedelta(hours=11, minutes=59))
    assert sessions.resolve(db, issued.token, IDLE) is not None  # touches last_seen_at
    db.commit()
    # 23:58 after issue but only 11:59 after the last touch: must still be alive.
    frozen_clock.advance(timedelta(hours=11, minutes=59))
    assert sessions.resolve(db, issued.token, IDLE) is not None


def test_idle_limit_is_inclusive_then_revokes_past_it(db, admin_user, frozen_clock) -> None:
    issued = sessions.issue(db, admin_user)
    db.commit()
    frozen_clock.advance(timedelta(hours=1))
    assert sessions.resolve(db, issued.token, IDLE) is not None  # last touch
    db.commit()
    frozen_clock.advance(IDLE)  # exactly the idle limit after that touch
    assert sessions.resolve(db, issued.token, IDLE) is not None  # not `>=`; touches again
    db.commit()
    frozen_clock.advance(IDLE + timedelta(seconds=1))  # one second past the limit
    assert sessions.resolve(db, issued.token, IDLE) is None
    db.commit()
    db.refresh(issued.session)
    assert issued.session.revoked_at == frozen_clock.now()


def test_revoked_session_is_rejected(db, admin_user) -> None:
    issued = sessions.issue(db, admin_user)
    sessions.revoke(db, issued.session)
    db.commit()
    assert sessions.resolve(db, issued.token, IDLE) is None


def test_csrf_matching(db, admin_user) -> None:
    issued = sessions.issue(db, admin_user)
    assert sessions.csrf_matches(issued.session, issued.csrf_token)
    assert not sessions.csrf_matches(issued.session, "wrong")
    assert not sessions.csrf_matches(issued.session, "")
    assert not sessions.csrf_matches(issued.session, None)


def test_csrf_same_length_wrong_token_is_rejected(db, admin_user) -> None:
    issued = sessions.issue(db, admin_user)
    last = issued.csrf_token[-1]
    wrong = issued.csrf_token[:-1] + ("A" if last != "A" else "B")
    assert len(wrong) == len(issued.csrf_token)
    assert sessions.csrf_matches(issued.session, wrong) is False


def test_csrf_non_ascii_is_a_mismatch_not_an_error(db, admin_user) -> None:
    issued = sessions.issue(db, admin_user)
    assert sessions.csrf_matches(issued.session, "café") is False
