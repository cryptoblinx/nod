import pytest

from nod.domain.legal import postal


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "<street>, Miami, FL <zip>",
        "100 Main Street, Miami, FL [zip]",
        "[street]",
        "<>",
        "[]",
        "100 Main Street <apartment>, Miami, FL 33101",
    ],
)
def test_angle_and_square_markers_blank_and_none_are_placeholders(value) -> None:
    assert postal.is_placeholder(value) is True
    assert postal.postal_problem(value) is not None


def test_a_real_address_is_not_a_placeholder() -> None:
    value = "100 Main Street, Miami, FL 33101"

    assert postal.is_placeholder(value) is False
    assert postal.postal_problem(value) is None


def test_the_problem_says_missing_or_placeholder() -> None:
    assert postal.postal_problem(None) == postal.MISSING == "missing"
    assert postal.postal_problem("  ") == postal.MISSING
    assert postal.postal_problem("<street>") == postal.PLACEHOLDER_CODE == "placeholder"
    assert postal.postal_problem("100 Main Street [zip]") == postal.PLACEHOLDER_CODE
