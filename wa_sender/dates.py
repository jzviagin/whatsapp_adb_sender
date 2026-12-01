"""Turning WhatsApp chat date headers ("Today", "Monday", "12 November 2026"...) into dates."""

import datetime as dt
import re

_TEXT_FORMATS = [
    "%B %d, %Y", "%d %B %Y", "%b %d, %Y", "%d %b %Y",
    "%B %d", "%d %B", "%b %d", "%d %b",
    "%A, %B %d, %Y", "%A, %d %B %Y",
]
_NUMERIC_FORMATS = {
    "DMY": ["%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%y", "%d.%m.%y"],
    "MDY": ["%m/%d/%Y", "%m.%d.%Y", "%m-%d-%Y", "%m/%d/%y", "%m.%d.%y"],
}


def parse_divider(text, today, words, date_order="DMY"):
    """Return the date a header refers to, or None if it cannot be read."""
    s = re.sub(r"\s+", " ", text.strip().lower())
    if not s:
        return None
    if s in [w.lower() for w in words["today"]]:
        return today
    if s in [w.lower() for w in words["yesterday"]]:
        return today - dt.timedelta(days=1)
    weekdays = [w.lower() for w in words["weekdays"]]
    if s in weekdays:
        back = (today.weekday() - weekdays.index(s)) % 7 or 7
        return today - dt.timedelta(days=back)

    formats = ["%Y-%m-%d"] + _NUMERIC_FORMATS[date_order] + _TEXT_FORMATS
    for fmt in formats:
        has_year = "%Y" in fmt or "%y" in fmt
        for year in ([None] if has_year else [today.year, today.year - 1]):
            try:
                if year is None:
                    return dt.datetime.strptime(s, fmt).date()
                # No year shown: WhatsApp means this year (or last year if that is in the future).
                d = dt.datetime.strptime(f"{s} {year}", fmt + " %Y").date()
            except ValueError:
                continue
            if d <= today:
                return d
    return None
