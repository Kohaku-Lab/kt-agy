"""Fixture for ``AgyCreature`` tests."""

import pytest


@pytest.fixture
def agy(kt_agy_installed, agy_on_path):
    """Fake agy on PATH and kt-agy installed in the isolated KT config."""
    return agy_on_path
