"""Gather data (fetching only what has gone stale), check it, write the site.

    python -m pointer_data --out site --cache cache

Every run rewrites the whole site from the cache, so the cache must hold
everything that is published. A run that fails its checks exits non-zero
and the workflow doesn't deploy, leaving the last good site live.
"""

from __future__ import annotations

import argparse
import calendar
import json
import math
import re
import sys
import time
from pathlib import Path

from . import celestrak, horizons, site, tle
from .fetch import Cache, FetchError

HOUR = 3600
DAY = 86400

TLE_MAX_AGE = 110 * 60  # the workflow runs every 2 h: fetch on every run
TLE_TOO_OLD = 36 * HOUR  # fail rather than publish TLEs older than this: GitHub runs
# the 2-hourly schedule only about once a day, so one failed Celestrak fetch
# leaves ~24 h old TLEs; devices treat the site as stale at 48 h
SATCAT_MAX_AGE = DAY
EXTRA_MAX_AGE = 12 * HOUR
EXTRA_MISSING_RECHECK = 7 * DAY
EXTRA_PER_RUN = 40
BODY_LIST_MAX_AGE = DAY

# Spacecraft ephemerides, sampled by how close the craft comes in the window.
# Distant craft move slowly across the sky, so hourly samples over a week are
# plenty. Within NEAR_AU (lunar orbiters, L1/L2) the motion and parallax need
# 10-minute samples. A craft that comes inside EARTH_ORBIT_AU (an Earth
# flyby, a high elliptical orbit) gets 2-minute samples over 2 days. One that
# stays inside it all window is in Earth orbit: track it from its TLE.
FAR = {"window": 7 * DAY, "step_min": 60, "refresh_when_left": 6 * DAY}
NEAR = {"window": 3 * DAY, "step_min": 10, "refresh_when_left": 2 * DAY}
FLYBY = {"window": 2 * DAY, "step_min": 2, "refresh_when_left": 1 * DAY}
BANDS = {b["step_min"]: b for b in (FAR, NEAR, FLYBY)}
NEAR_AU = 0.05
EARTH_ORBIT_AU = 0.001  # 150 000 km
NO_EPHEM_RECHECK = 7 * DAY
ERROR_RECHECK = 90 * 60
HORIZONS_BUDGET = 20 * 60  # seconds of Horizons queries per run
HORIZONS_PAUSE = 0.3

# Checks before publishing, against the last good build.
MIN_TLE_FRACTION = 0.8
MIN_SPACECRAFT_FRACTION = 0.5


def log(msg: str) -> None:
    print(msg, flush=True)


def jd_to_unix(jd: float) -> float:
    return (jd - 2440587.5) * DAY


class Builder:
    def __init__(self, cache: Cache, root: Path, now: float, offline: bool = False, max_spacecraft: int | None = None):
        self.cache = cache
        self.root = root
        self.now = now
        self.offline = offline
        self.max_spacecraft = max_spacecraft
        self.sources: dict[str, float] = {}
        self.warnings: list[str] = []

    def stale(self, fetched: float | None, max_age: float) -> bool:
        return not self.offline and (fetched is None or self.now - fetched > max_age)

    # --- Satellites -----------------------------------------------------

    def active_tles(self) -> list[tle.Tle]:
        st = self.cache.section("celestrak")
        raw = self.cache.path("raw", "active.tle")
        if self.stale(st.get("active_fetched"), TLE_MAX_AGE):
            try:
                sets = celestrak.group("active")
                raw.write_text("".join(t.text() for t in sets), "utf-8")
                st["active_fetched"] = self.now
                log(f"celestrak: {len(sets)} active TLEs")
            except FetchError as e:
                self.warnings.append(f"celestrak active: {e}")
                log(f"celestrak: active fetch failed, using cache: {e}")
        fetched = st.get("active_fetched")
        if fetched is None or not raw.exists():
            raise SystemExit("no active TLEs, fetched or cached")
        if self.now - fetched > TLE_TOO_OLD:
            raise SystemExit(f"active TLEs are {(self.now - fetched) / HOUR:.1f} h old")
        self.sources["tle"] = fetched
        return tle.parse(raw.read_text("utf-8"))[0]

    def extra_tles(self, have: set[int]) -> list[tle.Tle]:
        """Objects listed in sources/extra_catnrs.txt that aren't in the
        active group (e.g. payloads no longer operating), one query each."""
        wanted = read_catnrs(self.root / "sources" / "extra_catnrs.txt")
        st = self.cache.section("extras")
        fetched = 0
        out = []
        for catnr in wanted:
            if catnr in have:
                continue
            e = st.get(str(catnr), {})
            age_limit = EXTRA_MAX_AGE if e.get("tle") else EXTRA_MISSING_RECHECK
            if fetched < EXTRA_PER_RUN and self.stale(e.get("checked"), age_limit):
                fetched += 1
                try:
                    t = celestrak.by_catnr(catnr)
                    e = {"checked": self.now, "tle": [t.name, t.line1, t.line2] if t else None}
                    st[str(catnr)] = e
                except FetchError as err:
                    self.warnings.append(f"celestrak {catnr}: {err}")
                time.sleep(0.5)
            if e.get("tle"):
                out.append(tle.Tle(*e["tle"]))
        log(f"celestrak: {len(out)} extra TLEs ({fetched} fetched this run)")
        return out

    def satcat(self) -> dict[int, dict]:
        st = self.cache.section("celestrak")
        path = self.cache.path("raw", "satcat_active.json")
        if self.stale(st.get("satcat_fetched"), SATCAT_MAX_AGE):
            try:
                records = celestrak.satcat("active")
                slim = {
                    str(r["NORAD_CAT_ID"]): {k: r.get(k) or "" for k in ("OBJECT_NAME", "OBJECT_ID", "LAUNCH_DATE")}
                    for r in records
                    if r.get("NORAD_CAT_ID")
                }
                path.write_text(json.dumps(slim, separators=(",", ":")), "utf-8")
                st["satcat_fetched"] = self.now
                log(f"celestrak: {len(slim)} SATCAT records")
            except FetchError as e:
                self.warnings.append(f"celestrak satcat: {e}")
        try:
            return {int(k): v for k, v in json.loads(path.read_text("utf-8")).items()}
        except (FileNotFoundError, ValueError):
            return {}  # search results just lack launch dates

    # --- Spacecraft -----------------------------------------------------

    def bodies(self) -> list[dict]:
        st = self.cache.section("horizons")
        if self.stale(st.get("list_fetched"), BODY_LIST_MAX_AGE):
            try:
                st["bodies"] = [b.__dict__ for b in horizons.list_spacecraft()]
                st["list_fetched"] = self.now
                log(f"horizons: {len(st['bodies'])} spacecraft listed")
            except FetchError as e:
                self.warnings.append(f"horizons list: {e}")
        return st.get("bodies", [])

    def needs_fetch(self, s: dict | None) -> bool:
        if not s:
            return True
        status, checked = s.get("status"), s.get("checked", 0)
        if status == "ok":
            band = BANDS.get(s.get("step_min"), FLYBY)
            return s.get("stop_unix", 0) - self.now < band["refresh_when_left"]
        if status == "error":
            return self.now - checked > ERROR_RECHECK
        return self.now - checked > NO_EPHEM_RECHECK

    def fetch_ephemeris(self, body_id: str) -> tuple[dict, list]:
        start = math.floor(self.now / HOUR) * HOUR - HOUR
        eph = self._query(body_id, start, FAR)
        if not eph.rows:
            return {"status": "none", "message": eph.message}, []
        nearest = min(r[3] for r in eph.rows)
        if max(r[3] for r in eph.rows) < EARTH_ORBIT_AU:
            return {"status": "earth-orbit", "message": "in Earth orbit: track it as a satellite"}, []
        band = FLYBY if nearest < EARTH_ORBIT_AU else NEAR if nearest < NEAR_AU else FAR
        if band is not FAR:
            time.sleep(HORIZONS_PAUSE)
            eph = self._query(body_id, start, band)
            if not eph.rows:
                return {"status": "none", "message": eph.message}, []
        stop = jd_to_unix(eph.rows[-1][0])
        return {"status": "ok", "step_min": band["step_min"], "stop_unix": stop}, eph.rows

    def _query(self, body_id: str, start: float, band: dict) -> horizons.Ephemeris:
        stop = start + band["window"]
        eph = horizons.ephemeris(body_id, start, stop, band["step_min"])
        if not eph.rows:
            # Coverage that ends inside the window: ask again up to its end.
            end = coverage_end(eph.message)
            if end and end > self.now + 2 * HOUR:
                time.sleep(HORIZONS_PAUSE)
                eph = horizons.ephemeris(body_id, start, end - 60, band["step_min"])
        return eph

    def spacecraft(self) -> tuple[list[dict], dict[str, list]]:
        st = self.cache.section("spacecraft")
        bodies = self.bodies()
        if self.max_spacecraft is not None:
            bodies = bodies[: self.max_spacecraft]
        # Refresh what's running out first, then new craft, then rechecks.
        order = {"ok": 0, None: 1}
        todo = sorted(
            (b for b in bodies if not self.offline and self.needs_fetch(st.get(b["id"]))),
            key=lambda b: order.get((st.get(b["id"]) or {}).get("status"), 2),
        )
        deadline = time.monotonic() + HORIZONS_BUDGET
        queried = 0
        for b in todo:
            if time.monotonic() > deadline:
                self.warnings.append(f"horizons: time budget used, {len(todo) - queried} left for next run")
                break
            queried += 1
            try:
                info, rows = self.fetch_ephemeris(b["id"])
            except FetchError as e:
                info, rows = {"status": "error", "message": str(e)[:200]}, []
            info["checked"] = self.now
            if info["status"] == "ok":
                write_rows(self.cache.path("spacecraft", f"{b['id']}.csv"), rows)
            elif info["status"] == "error" and (st.get(b["id"]) or {}).get("status") == "ok":
                # Keep publishing the old ephemeris while it still covers now.
                old = st[b["id"]]
                if old.get("stop_unix", 0) > self.now:
                    old["checked"] = self.now
                    info = old
            st[b["id"]] = info
            time.sleep(HORIZONS_PAUSE)
        if queried:
            log(f"horizons: {queried} ephemeris queries")
            self.sources["spacecraft"] = self.now
        else:
            self.sources["spacecraft"] = self.cache.state.get("last_build", {}).get("spacecraft_updated", self.now)

        out, ephems = [], {}
        for b in bodies:
            info = dict(st.get(b["id"]) or {"status": "unchecked"})
            entry = {"id": b["id"], "name": b["name"], "designation": b.get("designation", ""), **info}
            if info.get("status") == "ok":
                rows = read_rows(self.cache.path("spacecraft", f"{b['id']}.csv"))
                rows = [r for r in rows if jd_to_unix(r[0]) >= self.now - 2 * HOUR]  # drop the past
                if rows:
                    ephems[b["id"]] = rows
                else:
                    entry.update(status="error", message="ephemeris expired")
            out.append(entry)
        return out, ephems

    # --- Whole build ----------------------------------------------------

    def run(self, out: Path) -> dict:
        tles = self.active_tles()
        tles += self.extra_tles({t.catnr for t in tles})
        satcat = self.satcat()
        spacecraft, ephems = self.spacecraft()
        self.cache.save()  # keep what was fetched even if the checks fail

        last = self.cache.state.get("last_build", {})
        check(len({t.catnr for t in tles}), len(ephems), last)

        manifest = site.write(out, tles, satcat, spacecraft, ephems, self.sources, self.now)
        self.cache.state["last_build"] = {
            "tle_count": manifest["tle"]["count"],
            "spacecraft_ok": manifest["spacecraft"]["with_ephemeris"],
            "spacecraft_updated": self.sources["spacecraft"],
            "generated_unix": manifest["generated_unix"],
        }
        self.cache.save()
        return manifest


def check(tle_count: int, spacecraft_ok: int, last: dict) -> None:
    problems = []
    if tle_count < celestrak.MIN_ACTIVE:
        problems.append(f"only {tle_count} TLEs")
    if last.get("tle_count") and tle_count < MIN_TLE_FRACTION * last["tle_count"]:
        problems.append(f"TLEs fell from {last['tle_count']} to {tle_count}")
    if last.get("spacecraft_ok", 0) >= 10 and spacecraft_ok < MIN_SPACECRAFT_FRACTION * last["spacecraft_ok"]:
        problems.append(f"spacecraft with ephemerides fell from {last['spacecraft_ok']} to {spacecraft_ok}")
    if problems:
        raise SystemExit("not publishing: " + "; ".join(problems))


_COVERAGE_END = re.compile(r"after A\.D\. (\d{4}-[A-Z]{3}-\d{2} \d{2}:\d{2})")


def coverage_end(message: str) -> float | None:
    m = _COVERAGE_END.search(message or "")
    if not m:
        return None
    return calendar.timegm(time.strptime(m.group(1).title(), "%Y-%b-%d %H:%M"))


def read_catnrs(path: Path) -> list[int]:
    out = []
    for line in path.read_text("utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(int(line))
    return out


def write_rows(path: Path, rows: list) -> None:
    path.write_text("".join(f"{jd:.6f},{ra:.9f},{dec:.9f},{d:.12g}\n" for jd, ra, dec, d in rows), "utf-8")


def read_rows(path: Path) -> list[tuple[float, float, float, float]]:
    try:
        return [tuple(float(x) for x in l.split(",")) for l in path.read_text("utf-8").splitlines() if l]
    except FileNotFoundError:
        return []


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pointer_data", description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, default=Path("site"))
    p.add_argument("--cache", type=Path, default=Path("cache"))
    p.add_argument("--offline", action="store_true", help="build from the cache only")
    p.add_argument("--max-spacecraft", type=int, help="only the first N spacecraft (for testing)")
    args = p.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    b = Builder(Cache(args.cache), root, time.time(), args.offline, args.max_spacecraft)
    manifest = b.run(args.out)
    for w in b.warnings:
        log(f"warning: {w}")
    log(
        f"built {args.out}: {manifest['tle']['count']} TLEs in {manifest['tle']['shards']} files, "
        f"{manifest['search']['keys']} search keys, "
        f"{manifest['spacecraft']['with_ephemeris']}/{manifest['spacecraft']['count']} spacecraft with ephemerides"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
