"""JPL Horizons: the spacecraft list and geocentric ephemerides."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from dataclasses import dataclass

from .fetch import FetchError, get

API = "https://ssd.jpl.nasa.gov/api/horizons.api"


@dataclass(frozen=True)
class Body:
    id: str  # Horizons ID, e.g. "-31"
    name: str
    designation: str  # international designator, e.g. "1977-084A", may be ""


class HorizonsError(FetchError):
    """Horizons answered, with an error about the query (no data for that
    body or time, unknown body...). Retrying soon won't help."""


def _query(params: dict) -> str:
    url = API + "?" + urllib.parse.urlencode({"format": "json", **params})
    text = get(url)
    try:
        body = json.loads(text)
    except ValueError as e:
        raise FetchError(f"Horizons: not JSON: {text[:200].strip()}") from e
    if "error" in body:
        raise HorizonsError(f"Horizons: {' '.join(str(body['error']).split())}")
    return body.get("result", "")


def _clean_name(name: str) -> str:
    # The name column is 34 characters wide, so the "(spacecraft)" suffix is
    # often cut short: "LCROSS Centaur Impactor (spacecraft". Drop it whole.
    name = re.sub(r"\s*\((s|sp|spa|spac|space|spacec|spacecr|spacecra|spacecraf|spacecraft)\)?\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*\($", "", name)
    return name.strip()


def parse_body_list(result: str) -> list[Body]:
    """Parse the COMMAND='MB' listing; keep spacecraft (negative IDs)."""
    lines = result.splitlines()
    spans = None
    out: list[Body] = []
    for line in lines:
        if spans is None:
            if line.lstrip().startswith("-------"):
                spans = [m.span() for m in re.finditer(r"-+", line)]
            continue
        if not re.match(r"\s*-\d+\s", line):
            continue
        cols = [line[a : (spans[i + 1][0] if i + 1 < len(spans) else len(line))].strip() for i, (a, _) in enumerate(spans)]
        body_id, name, designation = cols[0], cols[1], cols[2] if len(cols) > 2 else ""
        if not name or "(simulation)" in name.lower() or name.upper().startswith("NEOCP"):
            continue
        out.append(Body(body_id, _clean_name(name) or name, designation))
    return out


def list_spacecraft() -> list[Body]:
    bodies = parse_body_list(_query({"COMMAND": "'MB'"}))
    if len(bodies) < 50:
        raise FetchError(f"Horizons body list: only {len(bodies)} spacecraft")
    return bodies


@dataclass
class Ephemeris:
    rows: list[tuple[float, float, float, float]]  # (jd_ut, ra_deg, dec_deg, delta_au)
    message: str = ""  # why there are no rows


def parse_ephemeris(result: str) -> Ephemeris:
    if "$$SOE" not in result:
        msg = next((l.strip() for l in result.splitlines() if "No ephemeris" in l or "ERROR" in l.upper()), "")
        return Ephemeris([], msg or result.strip()[:200])
    block = result.split("$$SOE", 1)[1].split("$$EOE", 1)[0]
    rows = []
    for line in block.strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        # JD, two flag columns, RA, Dec, delta, deldot
        try:
            rows.append((float(f[0]), float(f[3]), float(f[4]), float(f[5])))
        except (ValueError, IndexError):
            continue  # "n.a." rows
    return Ephemeris(rows, "" if rows else "no usable rows")


def _ut(unix: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(unix))


def ephemeris(body_id: str, start_unix: float, stop_unix: float, step_minutes: int) -> Ephemeris:
    """Geocentric astrometric RA/Dec (ICRF) and range, sampled every step.

    When Horizons itself refuses (no data for the window, unknown body), the
    result has no rows and its reason in message. Network failures raise.
    """
    try:
        result = _ephemeris_query(body_id, start_unix, stop_unix, step_minutes)
    except HorizonsError as e:
        return Ephemeris([], str(e).removeprefix("Horizons: ").strip()[:300])
    return parse_ephemeris(result)


def _ephemeris_query(body_id: str, start_unix: float, stop_unix: float, step_minutes: int) -> str:
    return _query(
        {
            "COMMAND": f"'{body_id}'",
            "EPHEM_TYPE": "OBSERVER",
            "CENTER": "'500@399'",  # geocentre: the device corrects for its own site
            "START_TIME": f"'{_ut(start_unix)}'",
            "STOP_TIME": f"'{_ut(stop_unix)}'",
            "STEP_SIZE": f"'{step_minutes} m'",
            "QUANTITIES": "'1,20'",
            "CSV_FORMAT": "YES",
            "ANG_FORMAT": "DEG",
            "CAL_FORMAT": "JD",
            "EXTRA_PREC": "YES",
            "TIME_TYPE": "UT",
            "OBJ_DATA": "NO",
        }
    )
