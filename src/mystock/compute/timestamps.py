"""Timestamp text codec for the DDL timestamp convention.

Stored timestamps are canonical ISO-8601 UTC with microseconds and a literal
``Z`` (``2026-07-31T14:04:34.868165Z``). ``iso`` writes that form, ``parse_ts``
reads it back — plus the looser forms older rows and vendor payloads carry
(second-precision ISO, bare date, ``YYYYMMDD``).

Both the reader (interpreting stored values) and the engine (stamping new
rows) need this, so it lives beside them rather than inside either one.
"""

from datetime import UTC, datetime
from typing import Final

_TS_FORMATS: Final = ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d", "%Y%m%d")


def iso(moment: datetime) -> str:
    """Canonical ISO-8601 UTC text matching the DDL timestamp convention."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def parse_ts(text: str) -> datetime:
    """Parse a stored timestamp (ISO-8601, bare date, or YYYYMMDD) as UTC."""
    text = text.strip()
    for fmt in _TS_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=UTC)
        except ValueError:
            continue
    raise ValueError(f"unparseable timestamp: {text!r}")
