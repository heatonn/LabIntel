from datetime import UTC, datetime

import pytest

from jft.timeutil import parse_jellyfin_time


def test_seven_fractional_digits_with_z():
    assert parse_jellyfin_time("2025-11-02T20:14:07.1234567Z") == datetime(
        2025, 11, 2, 20, 14, 7, 123456, tzinfo=UTC
    )


def test_offset_is_converted_to_utc():
    assert parse_jellyfin_time("2025-11-02T22:14:07+02:00") == datetime(
        2025, 11, 2, 20, 14, 7, tzinfo=UTC
    )


def test_naive_timestamp_is_assumed_utc():
    assert parse_jellyfin_time("2025-11-02T20:14:07") == datetime(
        2025, 11, 2, 20, 14, 7, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "raw", [None, "", "0001-01-01T00:00:00.0000000Z", "0001-01-01T00:00:00", "not a date"]
)
def test_missing_unset_or_garbage_is_none(raw):
    assert parse_jellyfin_time(raw) is None
