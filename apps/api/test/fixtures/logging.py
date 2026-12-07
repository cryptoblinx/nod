import logging
from collections.abc import Iterator

import pytest


@pytest.fixture
def clean_root_logger() -> Iterator[None]:
    """Remove any handlers a test adds to the root logger (they hold open files)."""
    root = logging.getLogger()
    before = list(root.handlers)
    level = root.level
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
