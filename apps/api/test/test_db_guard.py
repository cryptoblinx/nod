import pytest
from fixtures.database import require_test_database

TEST_URL = "postgresql+psycopg://u:s3cretpw@127.0.0.1:5432/nod_test"
REAL_URL = "postgresql+psycopg://u:s3cretpw@127.0.0.1:5432/nod"
UNPARSEABLE_URL = "not a url s3cretpw"


def test_accepts_a_database_whose_name_ends_in_test() -> None:
    assert require_test_database(TEST_URL) == TEST_URL


def test_refuses_a_database_whose_name_does_not_end_in_test() -> None:
    with pytest.raises(pytest.fail.Exception) as refusal:
        require_test_database(REAL_URL)
    message = str(refusal.value)
    assert "nod" in message
    assert "s3cretpw" not in message


def test_the_rendered_failure_traceback_does_not_show_the_url() -> None:
    # pytest prints a failing frame's arguments, so the password would leak through the report.
    with pytest.raises(pytest.fail.Exception) as refusal:
        require_test_database(REAL_URL)
    assert "s3cretpw" not in str(refusal.getrepr(style="long", funcargs=True))


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u:s3cretpw@127.0.0.1:5432/",
        "postgresql+psycopg://u:s3cretpw@127.0.0.1:5432/test_nod",
        "postgresql+psycopg://u:s3cretpw@127.0.0.1:5432/postgres",
    ],
)
def test_refuses_missing_or_non_matching_names_without_leaking_the_password(url) -> None:
    with pytest.raises(pytest.fail.Exception) as refusal:
        require_test_database(url)
    assert "s3cretpw" not in str(refusal.value)


def test_refuses_an_unparseable_url_without_echoing_it() -> None:
    with pytest.raises(pytest.fail.Exception) as refusal:
        require_test_database(UNPARSEABLE_URL)
    assert "s3cretpw" not in str(refusal.value)
    assert "s3cretpw" not in str(refusal.getrepr(style="long", funcargs=True))
