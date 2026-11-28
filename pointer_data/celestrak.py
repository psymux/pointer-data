"""Celestrak: GP elements (TLE format) and SATCAT records."""

from __future__ import annotations

import json

from . import tle
from .fetch import FetchError, get

GP = "https://celestrak.org/NORAD/elements/gp.php"
SATCAT = "https://celestrak.org/satcat/records.php"

MIN_ACTIVE = 1000  # far fewer than this means Celestrak sent an error page


def group(name: str) -> list[tle.Tle]:
    text = get(f"{GP}?GROUP={name}&FORMAT=tle")
    sets, _ = tle.parse(text)
    if len(sets) < MIN_ACTIVE:
        # Celestrak answers some refusals (e.g. "not updated since your last
        # download") with a short text body rather than an HTTP error.
        raise FetchError(f"Celestrak GROUP={name}: only {len(sets)} TLEs: {text[:200].strip()}")
    return sets


def by_catnr(catnr: int) -> tle.Tle | None:
    """One object's TLE, or None when Celestrak has no current elements."""
    try:
        text = get(f"{GP}?CATNR={catnr}&FORMAT=tle")
    except FetchError as e:
        if e.status == 404:  # e.g. objects without public elements
            return None
        raise
    sets, _ = tle.parse(text)
    for s in sets:
        if s.catnr == catnr:
            return s
    if "No GP data found" in text:
        return None
    raise FetchError(f"Celestrak CATNR={catnr}: unexpected reply: {text[:200].strip()}")


def satcat(group_name: str) -> list[dict]:
    text = get(f"{SATCAT}?GROUP={group_name}&FORMAT=json")
    try:
        records = json.loads(text)
    except ValueError as e:
        raise FetchError(f"Celestrak SATCAT: not JSON: {text[:200].strip()}") from e
    if not isinstance(records, list):
        raise FetchError("Celestrak SATCAT: unexpected JSON")
    return records
