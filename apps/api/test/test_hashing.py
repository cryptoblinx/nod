from nod.domain.messages.hashing import content_hash

BASE = ("Subject", "Body line\nsecond line", "Footer text", "Sam Brandco")


def test_the_hash_changes_with_subject_body_and_footer() -> None:
    reference = content_hash(*BASE)
    assert len(reference) == 64
    assert content_hash("Other", *BASE[1:]) != reference
    assert content_hash(BASE[0], "Other body", *BASE[2:]) != reference
    assert content_hash(*BASE[:2], "Other footer", BASE[3]) != reference


def test_the_hash_ignores_line_ending_style() -> None:
    windows = tuple(part.replace("\n", "\r\n") for part in BASE)
    assert content_hash(*windows) == content_hash(*BASE)


def test_moving_text_between_fields_changes_the_hash() -> None:
    assert content_hash("ab", "c", "d", "e") != content_hash("a", "bc", "d", "e")


def test_the_visible_sender_name_is_part_of_the_hash() -> None:
    reference = content_hash(*BASE)
    assert content_hash(*BASE[:3], "Another Sender") != reference
    assert content_hash("Subject", "Body", "Footer", "Sam") != content_hash(
        "Subject", "Body", "FooterSam", ""
    )
