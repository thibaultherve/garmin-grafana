"""The fixtures stay anonymous, and the bench never reaches a real service."""

from __future__ import annotations

from bench.leaks import leaks
from conftest import FIXTURES


def test_no_fixture_holds_a_real_date_place_identifier_or_token():
    assert leaks(FIXTURES) == []
