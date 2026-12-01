"""Timestamp normalization. Jellyfin sends ISO 8601 with up to 7 fractional digits."""

import re
from datetime import UTC, datetime

_FRACTION = re.compile(r"(\.\d{6})\d+")

# Jellyfin uses .NET's DateTime.MinValue for "never set".
_UNSET_YEAR = 1


def parse_jellyfin_time(raw: str | None) -> datetime | None:
    """Return an aware UTC datetime, or None when the value is missing, unset or unparseable.

    Callers keep the raw string alongside the result, so an unparseable value is still visible.
    Naive timestamps are assumed to already be UTC.
    """
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(_FRACTION.sub(r"\1", raw.strip()))
    except ValueError:
        return None
    if parsed.year == _UNSET_YEAR:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
