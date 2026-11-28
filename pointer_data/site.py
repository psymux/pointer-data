"""Write the published site from gathered data. No network access here.

Layout (all under v1/, described in FORMAT.md):
  manifest.json            when each section was updated, and counts
  tle/<catnr // 100>.txt   3-line TLEs, sorted by catalogue number
  search/<key>.txt         catnr|name|launch_date|intdes, one object per line
  spacecraft/index.json    every Horizons spacecraft and whether it has data
  spacecraft/index.txt     the same as id|name|designation|status lines
  spacecraft/<id>.csv      jd_ut,ra_deg,dec_deg,delta_au (geocentric, ICRF)
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

from .tle import Tle

SCHEMA = 1


def search_keys(name: str) -> set[str]:
    """Index keys for a name (see FORMAT.md for how the device picks one).

    Words are runs of a-z0-9 in the lower-cased name. A word with a letter
    gives its first two characters ("starlink" -> "st"); an all-digit word of
    two or more digits gives "num" + its first two digits ("1234" -> "num12"),
    which splits big families like STARLINK-1234 into small files."""
    keys = set()
    for w in re.findall(r"[a-z0-9]+", name.lower()):
        if len(w) < 2:
            continue
        keys.add("num" + w[:2] if w.isdigit() else w[:2])
    return keys


def tle_shard(catnr: int) -> str:
    return f"{catnr // 100}"


def _clean_field(s: str) -> str:
    return s.replace("|", "/").replace("\n", " ").strip()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(
    out: Path,
    tles: list[Tle],
    satcat: dict[int, dict],
    spacecraft: list[dict],
    ephemerides: dict[str, list[tuple[float, float, float, float]]],
    sources: dict[str, float],
    now: float | None = None,
) -> dict:
    """Write the site under out (replacing it). Returns the manifest."""
    now = time.time() if now is None else now
    if out.exists():
        shutil.rmtree(out)
    v1 = out / "v1"
    digest = hashlib.sha256()

    # TLEs, sharded by catalogue number.
    by_catnr = {t.catnr: t for t in tles}
    shards: dict[str, list[Tle]] = defaultdict(list)
    for catnr in sorted(by_catnr):
        shards[tle_shard(catnr)].append(by_catnr[catnr])
    (v1 / "tle").mkdir(parents=True)
    for key, sets in shards.items():
        data = "".join(t.text() for t in sets).encode()
        (v1 / "tle" / f"{key}.txt").write_bytes(data)
        digest.update(data)
    tle_hash = digest.hexdigest()

    # Search index over every object with a TLE.
    index: dict[str, list[str]] = defaultdict(list)
    for catnr, t in by_catnr.items():
        rec = satcat.get(catnr, {})
        name = _clean_field(rec.get("OBJECT_NAME") or t.name)
        line = f"{catnr}|{name}|{_clean_field(rec.get('LAUNCH_DATE') or '')}|{_clean_field(rec.get('OBJECT_ID') or '')}"
        for key in search_keys(name) | search_keys(t.name):
            index[key].append(line)
    (v1 / "search").mkdir(parents=True)
    search_digest = hashlib.sha256()
    for key in sorted(index):
        lines = sorted(set(index[key]), key=lambda l: (l.split("|")[1].lower(), int(l.split("|")[0])))
        data = ("\n".join(lines) + "\n").encode()
        (v1 / "search" / f"{key}.txt").write_bytes(data)
        search_digest.update(data)

    # Spacecraft.
    (v1 / "spacecraft").mkdir(parents=True)
    sc_digest = hashlib.sha256()
    entries = []
    for sc in sorted(spacecraft, key=lambda s: s["name"].lower()):
        rows = ephemerides.get(sc["id"]) if sc.get("status") == "ok" else None
        entry = {k: sc[k] for k in ("id", "name", "designation", "status") if k in sc}
        if sc.get("message"):
            entry["message"] = sc["message"]
        if rows:
            data = ("# jd_ut,ra_deg,dec_deg,delta_au (geocentric astrometric, ICRF)\n" + "".join(
                f"{jd:.6f},{ra:.6f},{dec:.6f},{d:.9g}\n" for jd, ra, dec, d in rows
            )).encode()
            (v1 / "spacecraft" / f"{sc['id']}.csv").write_bytes(data)
            sc_digest.update(data)
            entry.update(
                start_jd=rows[0][0],
                stop_jd=rows[-1][0],
                step_min=sc.get("step_min"),
                rows=len(rows),
                min_delta_au=round(min(r[3] for r in rows), 9),
            )
        elif entry.get("status") == "ok":
            entry["status"] = "error"
            entry["message"] = "ephemeris missing from cache"
        entries.append(entry)
    sc_index = json.dumps(entries, separators=(",", ":")).encode()
    (v1 / "spacecraft" / "index.json").write_bytes(sc_index)
    sc_digest.update(sc_index)
    # The same, as lines a small device can stream and match one at a time.
    sc_lines = "".join(
        "|".join(_clean_field(str(e.get(k, ""))) for k in ("id", "name", "designation", "status")) + "\n" for e in entries
    ).encode()
    (v1 / "spacecraft" / "index.txt").write_bytes(sc_lines)
    sc_ok = sum(1 for e in entries if e["status"] == "ok")

    manifest = {
        "schema": SCHEMA,
        "generated_unix": int(now),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "tle": {
            "count": len(by_catnr),
            "shards": len(shards),
            "updated_unix": int(sources.get("tle", 0)),
            "sha256": tle_hash,
        },
        "search": {"keys": len(index), "sha256": search_digest.hexdigest()},
        "spacecraft": {
            "count": len(entries),
            "with_ephemeris": sc_ok,
            "updated_unix": int(sources.get("spacecraft", 0)),
            "sha256": sc_digest.hexdigest(),
        },
        "sources": {k: int(v) for k, v in sorted(sources.items())},
    }
    (v1 / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", "utf-8")
    _write_index_html(out, manifest)
    return manifest


def _write_index_html(out: Path, m: dict) -> None:
    out.joinpath("index.html").write_text(
        f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>pointer-data</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:40rem;margin:2rem auto;padding:0 1rem}}code{{background:#eee;padding:0 .2em}}</style>
</head><body>
<h1>pointer-data</h1>
<p>Pre-fetched satellite and spacecraft data for the pointer firmware. Generated {m['generated']}.</p>
<ul>
<li>{m['tle']['count']} satellites with TLEs (Celestrak)</li>
<li>{m['spacecraft']['with_ephemeris']} of {m['spacecraft']['count']} Horizons spacecraft with a current ephemeris (JPL)</li>
</ul>
<p>Start at <a href="v1/manifest.json"><code>v1/manifest.json</code></a>.
Orbital data courtesy of <a href="https://celestrak.org/">CelesTrak</a>; ephemerides from
<a href="https://ssd.jpl.nasa.gov/horizons/">JPL Horizons</a>.</p>
</body></html>
""",
        "utf-8",
    )
