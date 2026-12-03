"""Offline tests: parsing, the build's cache rules and checks, the site layout.

    python -m unittest discover -s tests
"""

import calendar
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pointer_data import build, horizons, site, tle
from pointer_data.fetch import Cache, FetchError

ISS = (
    "ISS (ZARYA)",
    "1 25544U 98067A   26331.91134031  .00003140  00000+0  63767-4 0  9997",
    "2 25544  51.6314 209.8520 0007387  72.3375 287.8420 15.49635013597133",
)
NOW = 1795853567  # 2026-11-28 08:12:47 UTC

MB_RESULT = """\
  ID#      Name                               Designation  IAU/aliases/other
  -------  ---------------------------------- -----------  -------------------
        3  Earth-Moon Barycenter                           EMB E-M Bary E-M Bar
       -9  ESCAPADE-Blue (spacecraft)         2025-260A
   -18900  LCROSS Centaur Impactor (spacecraft2009-031B
      -31  Voyager 1 (spacecraft)             1977-084A
     -156  Aditya-L1                          2023-132A
     -997  NEOCP 6Q0B44E                                   B44E
  -937023  2022 TTX (simulation)              TTX22
"""

EPHEM_RESULT = """\
Date_________JDUT, , , R.A.___(ICRF), DEC____(ICRF),             delta,     deldot,
***********************************************************************************
$$SOE
2461372.500000000, , , 258.893254752,  12.046954565,  173.264616778342, 21.4978937,
2461372.541666667, , , 258.893501645,  12.046907626,  173.265133876195, 21.4804900,
2461372.583333333, , , n.a., n.a., n.a., n.a.,
$$EOE
"""


class TleTests(unittest.TestCase):
    def test_parse_and_checksum(self):
        sets, rejected = tle.parse("\r\n".join(ISS) + "\r\n")
        self.assertEqual(rejected, 0)
        self.assertEqual(sets[0].name, "ISS (ZARYA)")
        self.assertEqual(sets[0].catnr, 25544)
        bad = ISS[1][:-1] + "0"
        sets, rejected = tle.parse("\n".join((ISS[0], bad, ISS[2])))
        self.assertEqual((sets, rejected), ([], 1))

    def test_alpha5(self):
        self.assertEqual(tle.decode_catnr("A0000"), 100000)
        self.assertEqual(tle.decode_catnr("Z9999"), 339999)
        self.assertEqual(tle.decode_catnr("J1234"), 181234)  # I is skipped
        self.assertEqual(tle.decode_catnr("25544"), 25544)

    def test_epoch(self):
        t = tle.Tle(*ISS)
        self.assertAlmostEqual(t.epoch_unix, calendar.timegm((2026, 11, 27, 0, 0, 0)) + 0.91134031 * 86400, places=3)


class HorizonsTests(unittest.TestCase):
    def test_body_list(self):
        bodies = horizons.parse_body_list(MB_RESULT)
        self.assertEqual(
            [(b.id, b.name, b.designation) for b in bodies],
            [
                ("-9", "ESCAPADE-Blue", "2025-260A"),
                ("-18900", "LCROSS Centaur Impactor", "2009-031B"),
                ("-31", "Voyager 1", "1977-084A"),
                ("-156", "Aditya-L1", "2023-132A"),
            ],
        )

    def test_ephemeris_rows(self):
        e = horizons.parse_ephemeris(EPHEM_RESULT)
        self.assertEqual(len(e.rows), 2)  # the n.a. row is skipped
        self.assertEqual(e.rows[0], (2461372.5, 258.893254752, 12.046954565, 173.264616778342))

    def test_no_ephemeris_is_not_an_error(self):
        msg = 'Horizons: No ephemeris for target "Mariner 2 (spacecraft)" after A.D. 1962-DEC-31 23:59:25.5602 UT'
        with mock.patch.object(horizons, "_ephemeris_query", side_effect=horizons.HorizonsError(msg)):
            e = horizons.ephemeris("-2", NOW, NOW + 3600, 60)
        self.assertEqual(e.rows, [])
        self.assertTrue(e.message.startswith("No ephemeris"))
        self.assertEqual(build.coverage_end(e.message), calendar.timegm((1962, 12, 31, 23, 59, 0)))

    def test_other_errors_raise(self):
        with mock.patch.object(horizons, "_ephemeris_query", side_effect=FetchError("HTTP 503")):
            with self.assertRaises(FetchError):
                horizons.ephemeris("-2", NOW, NOW + 3600, 60)


class SiteTests(unittest.TestCase):
    def test_search_keys(self):
        self.assertEqual(site.search_keys("STARLINK-1234"), {"st", "num12"})
        self.assertEqual(site.search_keys("ISS (ZARYA)"), {"is", "za"})
        self.assertEqual(site.search_keys("COSMOS 2251 DEB"), {"co", "num22", "de"})
        self.assertEqual(site.search_keys("X 1"), set())

    def test_layout(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "site"
            rows = [(2461372.5, 258.9, 12.0, 173.26), (2461372.54, 258.91, 12.01, 173.27)]
            m = site.write(
                out,
                [tle.Tle(*ISS)],
                {25544: {"OBJECT_NAME": "ISS (ZARYA)", "LAUNCH_DATE": "1998-11-20", "OBJECT_ID": "1998-067A"}},
                [
                    {"id": "-31", "name": "Voyager 1", "designation": "1977-084A", "status": "ok", "step_min": 60},
                    {"id": "-2", "name": "Mariner 2", "designation": "", "status": "none", "message": "No ephemeris"},
                ],
                {"-31": rows},
                {"tle": NOW - 100, "spacecraft": NOW},
                NOW,
            )
            v1 = out / "v1"
            self.assertEqual((v1 / "tle" / "255.txt").read_text(), "\n".join(ISS) + "\n")
            self.assertEqual((v1 / "search" / "za.txt").read_text(), "25544|ISS (ZARYA)|1998-11-20|1998-067A\n")
            index = json.loads((v1 / "spacecraft" / "index.json").read_text())
            self.assertEqual([e["name"] for e in index], ["Mariner 2", "Voyager 1"])
            self.assertEqual(index[1]["rows"], 2)
            self.assertEqual(len((v1 / "spacecraft" / "-31.csv").read_text().splitlines()), 3)
            self.assertFalse((v1 / "spacecraft" / "-2.csv").exists())
            self.assertEqual(
                (v1 / "spacecraft" / "index.txt").read_text(), "-2|Mariner 2||none\n-31|Voyager 1|1977-084A|ok\n"
            )
            self.assertEqual(json.loads((v1 / "manifest.json").read_text()), m)
            self.assertEqual((m["schema"], m["tle"]["count"], m["spacecraft"]["with_ephemeris"]), (1, 1, 1))
            self.assertTrue((out / "index.html").exists())


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Cache(Path(self.tmp.name))
        self.b = build.Builder(self.cache, Path(self.tmp.name), NOW)

    def tearDown(self):
        self.tmp.cleanup()

    def test_refetch_rules(self):
        nf = self.b.needs_fetch
        self.assertTrue(nf(None))
        self.assertFalse(nf({"status": "ok", "step_min": 60, "stop_unix": NOW + 6.5 * 86400}))
        self.assertTrue(nf({"status": "ok", "step_min": 60, "stop_unix": NOW + 5.5 * 86400}))
        self.assertFalse(nf({"status": "ok", "step_min": 10, "stop_unix": NOW + 2.5 * 86400}))
        self.assertTrue(nf({"status": "ok", "step_min": 10, "stop_unix": NOW + 1.5 * 86400}))
        self.assertFalse(nf({"status": "none", "checked": NOW - 86400}))
        self.assertTrue(nf({"status": "none", "checked": NOW - 8 * 86400}))
        self.assertTrue(nf({"status": "error", "checked": NOW - 2 * 3600}))

    def test_near_craft_get_fine_steps(self):
        far = horizons.Ephemeris([(2461372.5, 1.0, 2.0, 0.01), (2461372.54, 1.1, 2.0, 0.01)])
        near = horizons.Ephemeris([(2461372.5, 1.0, 2.0, 0.01), (2461372.507, 1.0, 2.0, 0.01)])
        with mock.patch.object(horizons, "ephemeris", side_effect=[far, near]) as q, mock.patch.object(build.time, "sleep"):
            info, rows = self.b.fetch_ephemeris("-21")
        self.assertEqual((info["status"], info["step_min"]), ("ok", 10))
        self.assertEqual(q.call_args_list[1].args[3], 10)
        self.assertEqual(rows, near.rows)

    def test_earth_orbit_craft_are_skipped(self):
        eph = horizons.Ephemeris([(2461372.5, 1.0, 2.0, 0.00005)])
        with mock.patch.object(horizons, "ephemeris", return_value=eph):
            info, rows = self.b.fetch_ephemeris("-48")
        self.assertEqual((info["status"], rows), ("earth-orbit", []))

    def test_flyby_gets_two_minute_steps(self):
        # Europa Clipper-like: far at the start of the window, inside 150 000 km later.
        far = horizons.Ephemeris([(2461372.5, 1.0, 2.0, 0.02), (2461376.5, 1.0, 2.0, 0.0001)])
        fine = horizons.Ephemeris([(2461372.5, 1.0, 2.0, 0.02), (2461372.501, 1.0, 2.0, 0.02)])
        with mock.patch.object(horizons, "ephemeris", side_effect=[far, fine]) as q, mock.patch.object(build.time, "sleep"):
            info, rows = self.b.fetch_ephemeris("-159")
        self.assertEqual((info["status"], info["step_min"]), ("ok", 2))
        self.assertEqual(q.call_args_list[1].args[3], 2)
        self.assertFalse(self.b.needs_fetch({**info, "stop_unix": NOW + 1.5 * 86400}))
        self.assertTrue(self.b.needs_fetch({**info, "stop_unix": NOW + 0.5 * 86400}))

    def test_horizons_refusal_is_none_not_error(self):
        with mock.patch.object(horizons, "_ephemeris_query", side_effect=horizons.HorizonsError("Horizons: Trajectory not found.")):
            info, rows = self.b.fetch_ephemeris("-1100533")
        self.assertEqual((info["status"], info["message"], rows), ("none", "Trajectory not found.", []))

    def test_checks(self):
        build.check(15000, 40, {"tle_count": 15800, "spacecraft_ok": 45})
        with self.assertRaises(SystemExit):
            build.check(500, 40, {})
        with self.assertRaises(SystemExit):
            build.check(10000, 40, {"tle_count": 15800})
        with self.assertRaises(SystemExit):
            build.check(15000, 10, {"spacecraft_ok": 45})

    def test_celestrak_refusal_uses_cache(self):
        raw = self.cache.path("raw", "active.tle")
        raw.write_text("\n".join(ISS) + "\n")
        self.cache.section("celestrak")["active_fetched"] = NOW - 3 * 3600
        with mock.patch.object(build.celestrak, "group", side_effect=FetchError("HTTP 403: not updated")):
            sets = self.b.active_tles()
        self.assertEqual([s.catnr for s in sets], [25544])
        self.assertEqual(self.b.sources["tle"], NOW - 3 * 3600)
        self.assertTrue(self.b.warnings)

    def test_day_old_tles_publish(self):
        # GitHub runs the schedule about daily: one failed fetch mustn't fail the build.
        self.cache.path("raw", "active.tle").write_text("\n".join(ISS) + "\n")
        self.cache.section("celestrak")["active_fetched"] = NOW - 25 * 3600
        with mock.patch.object(build.celestrak, "group", side_effect=FetchError("down")):
            sets = self.b.active_tles()
        self.assertEqual([s.catnr for s in sets], [25544])

    def test_too_old_tles_fail(self):
        self.cache.path("raw", "active.tle").write_text("\n".join(ISS) + "\n")
        self.cache.section("celestrak")["active_fetched"] = NOW - build.TLE_TOO_OLD - 3600
        with mock.patch.object(build.celestrak, "group", side_effect=FetchError("down")):
            with self.assertRaises(SystemExit):
                self.b.active_tles()


if __name__ == "__main__":
    unittest.main()
