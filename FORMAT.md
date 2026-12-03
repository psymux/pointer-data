# Data format, v1

Everything is under `https://<owner>.github.io/pointer-data/v1/`. Files are
plain text or JSON, served with ETags (send `If-None-Match` to get a 304 when
nothing changed). A breaking change gets a new `v2/` alongside `v1/`.

## `manifest.json`

Small; poll it (hourly is plenty) to learn what changed.

```json
{
 "schema": 1,
 "generated_unix": 1795853567,
 "generated": "2026-11-28T08:12:47Z",
 "tle": {"count": 15817, "shards": 424, "updated_unix": 1795853265, "sha256": "..."},
 "search": {"keys": 551, "sha256": "..."},
 "spacecraft": {"count": 258, "with_ephemeris": 40, "updated_unix": 1795853567, "sha256": "..."},
 "sources": {"spacecraft": 1795853567, "tle": 1795853265}
}
```

- `tle.updated_unix`: when Celestrak's data was fetched. Treat the site as
  stale if this is more than 48 h old (the build publishes TLEs up to 36 h
  old when a Celestrak fetch fails).
- `sha256` values change whenever that section's content does; compare
  them to skip refetching.

## `tle/<n>.txt`: satellites

Three-line TLEs (name, line 1, line 2) for catalogue numbers `n*100` to
`n*100+99`, sorted by number. ISS (25544) is in `tle/255.txt`. Contains
Celestrak's `active` group plus `sources/extra_catnrs.txt`.

## `search/<key>.txt`: satellite names

One object per line, sorted by name:

```
catnr|name|launch_date|international_designator
25544|ISS (ZARYA)|1998-11-20|1998-067A
```

Launch date and designator may be empty. To search:

1. Lower-case the query and split it into words: runs of `a-z0-9`.
2. Pick a key. If a word is two or more digits, use `num` plus its first two
   digits (`starlink 1234` → `num12`); otherwise use the first two
   characters of the first word of two or more characters (`iss` → `is`).
3. Fetch `search/<key>.txt` (404 means no matches), and keep the lines whose
   lower-cased name contains every query word. Stop at your result limit.

A query that is just a number is a catalogue number: look in `tle/` directly.

## `spacecraft/index.json`: Horizons spacecraft

```json
[{"id": "-31", "name": "Voyager 1", "designation": "1977-084A", "status": "ok",
  "start_jd": 2461372.5, "stop_jd": 2461379.5, "step_min": 60, "rows": 169,
  "min_delta_au": 173.26},
 {"id": "-2", "name": "Mariner 2", "designation": "1962-041A", "status": "none",
  "message": "No ephemeris for target \"Mariner 2 (spacecraft)\" after A.D. 1962-DEC-31 ..."}]
```

`spacecraft/index.txt` has the same entries, sorted by name, as lines a
device can stream without holding the whole index in memory:

```
-31|Voyager 1|1977-084A|ok
-2|Mariner 2|1962-041A|none
```

`status`:
- `ok`: `spacecraft/<id>.csv` exists.
- `none`: Horizons has no data for now (mission over, not launched, or
  Horizons can't compute it); rechecked weekly.
- `earth-orbit`: within 150 000 km of Earth for the whole week; track it
  as a satellite instead.
- `error`, `unchecked`: no data this time; may appear on a later build.

## `spacecraft/<id>.csv`: ephemerides

```
# jd_ut,ra_deg,dec_deg,delta_au (geocentric astrometric, ICRF)
2461372.791667,254.031646,-19.953133,0.0109779617
```

- Geocentric, so one file works for every site. Astrometric RA/Dec in the
  ICRF (J2000) frame, light time included, range in AU.
- From 1 h before the build, sampled by how close the craft comes:

  | Nearest in the window | Step | Window |
  |---|---|---|
  | beyond 0.05 AU | 60 min | 7 days |
  | 0.001–0.05 AU (lunar orbiters, L1/L2) | 10 min | 3 days |
  | inside 0.001 AU (Earth flybys, high orbits) | 2 min | 2 days |

  `step_min` in the index says which. A device short of memory can keep just
  the rows around now.

To point at it from a site:
1. Interpolate RA, Dec and range at the time (mind the RA wrap at 360°).
2. Convert to a geocentric vector, subtract the site's geocentric position
   (this matters for near craft: about 0.24° at 0.01 AU), and convert back.
3. Precess J2000 → date, then convert to azimuth and altitude.
