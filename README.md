# pointer-data

Pre-fetched satellite and spacecraft data for the
[pointer](https://github.com/psymux/pointer) firmware, built by GitHub Actions
and published on GitHub Pages. The pointer reads this one site instead of
querying Celestrak and JPL Horizons itself.

- **Satellites**: Celestrak's `active` group (about 16 000 TLEs) plus the
  extra objects in [`sources/extra_catnrs.txt`](sources/extra_catnrs.txt),
  with a name search index carrying launch dates from SATCAT.
- **Spacecraft**: geocentric ephemerides for every Horizons spacecraft with
  current data.

The file formats are in [FORMAT.md](FORMAT.md).

## How it runs

[`.github/workflows/data.yml`](.github/workflows/data.yml) runs every 2 hours,
on demand, and on pushes that change the build:

1. Restores the cache of raw downloads from the last run.
2. Fetches only what has gone stale:

   | Source | Refetched |
   |---|---|
   | Celestrak `GROUP=active` TLEs | every run (Celestrak updates every 2 h) |
   | Celestrak SATCAT (launch dates) | daily |
   | Extra catalogue numbers | every 12 h, at most 40 per run |
   | Horizons spacecraft list | daily |
   | Horizons ephemerides | daily for each craft with data; weekly recheck for those without |

3. Checks the result: at least 1000 TLEs and not under 80% of the last build,
   and spacecraft with data not under half the last build. A failing check
   fails the run, so nothing is deployed and the last good site stays up.
4. Writes `site/` and deploys it to Pages. Nothing is committed, so the data
   doesn't build up in git history.

Runs take a minute or two; the first, or one after the cache is lost, takes
about 10 minutes while it checks every Horizons spacecraft.

## Run it locally

Python 3.10+, standard library only.

```
python -m unittest discover -s tests
python -m pointer_data --out site --cache cache
python -m pointer_data --out site --cache cache --offline   # from the cache only
```

Celestrak refuses a second download of the same group within 2 hours (HTTP
403), so a local build soon after another falls back to its cache.

## Upkeep

- **Schedule**: GitHub disables scheduled workflows in a public repo after
  60 days without activity. The workflow re-enables itself on each run; if it
  ever stops, enable it again from the Actions tab.
- **Etiquette**: one request per Celestrak group per run, and Horizons
  queries one at a time. Set `POINTER_DATA_CONTACT` in the workflow to add a
  contact URL to the User-Agent.
- **Adding satellites** that aren't in the `active` group: add their catalogue
  numbers to `sources/extra_catnrs.txt`.

## Credits

Orbital data from [CelesTrak](https://celestrak.org/). Ephemerides from
[JPL Horizons](https://ssd.jpl.nasa.gov/horizons/) (NASA/JPL-Caltech).
