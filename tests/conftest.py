import pytest

from cordis import Context


@pytest.fixture
def root() -> Context:
    return Context()
