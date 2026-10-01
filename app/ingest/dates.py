"""Parseo tolerante de fechas: ISO 8601, RFC 2822 y formato largo en español."""

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

_MESES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}
# "28 de septiembre de 2026 a las 16:25" / "3 de marzo de 2026"
_ES_LONG = re.compile(
    r"(\d{1,2})\s+de\s+([a-záéíóú]+)\s+(?:de|del)\s+(\d{4})(?:\D+(\d{1,2}):(\d{2}))?", re.I
)
# "28/09/2026" o "28-09-2026 16:25"
_DMY = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?:\D+(\d{1,2}):(\d{2}))?")


def _aware(dt: datetime, tz: str | None) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz) if tz else UTC)
    return dt.astimezone(UTC)


def parse_date(value: str | None, tz: str | None = None) -> datetime | None:
    if not value:
        return None
    text = " ".join(value.split())
    try:
        return _aware(datetime.fromisoformat(text.replace("Z", "+00:00")), tz)
    except ValueError:
        pass
    try:
        return _aware(parsedate_to_datetime(text), tz)
    except (TypeError, ValueError, IndexError):
        pass
    m = _ES_LONG.search(text)
    if m and m.group(2).lower() in _MESES:
        day, month, year = int(m.group(1)), _MESES[m.group(2).lower()], int(m.group(3))
        hour, minute = int(m.group(4) or 0), int(m.group(5) or 0)
        try:
            return _aware(datetime(year, month, day, hour, minute), tz)
        except ValueError:
            return None
    m = _DMY.search(text)
    if m:
        try:
            return _aware(
                datetime(
                    int(m.group(3)),
                    int(m.group(2)),
                    int(m.group(1)),
                    int(m.group(4) or 0),
                    int(m.group(5) or 0),
                ),
                tz,
            )
        except ValueError:
            return None
    return None
