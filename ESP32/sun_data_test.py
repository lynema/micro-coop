"""Run from the ESP32 folder on a PC:  python3 sun_data_test.py   or   micropython sun_data_test.py

Checks sun_calc, the month cache and its DST handling against two years of real API data kept in
../dev/fixtures (2026 and 2027, 40.74N). The fixture tests are skipped if that folder is missing,
so this file is also safe to leave on the board.
"""
import json
import os
import sys
import time
import unittest

# PC stand-ins for things only the board has (urequests, time.ticks_*)
if "urequests" not in sys.modules:
    try:
        import urequests
    except ImportError:
        class _Requests:
            pass
        sys.modules["urequests"] = _Requests()
if not hasattr(sys, "print_exception"):
    sys.print_exception = lambda e: None
if not hasattr(time, "ticks_ms"):
    time.ticks_ms = lambda: int(time.monotonic() * 1000)
    time.ticks_add = lambda t, d: t + d
    time.ticks_diff = lambda a, b: a - b

import sun_calc
import sun_data_utils as sd
from time_utils import parse_time, offset_minutes, clock12

LAT, LNG, ELEV = 40.741895, -73.989308, 42
FIX = "../dev/fixtures/sun_nyc_%d.json"
TMP = "/tmp/sun_data_test_cache"


def load_fixture(year):
    try:
        with open(FIX % year) as f:
            return json.load(f)["days"]
    except OSError:
        return None


F2026, F2027 = load_fixture(2026), load_fixture(2027)


def clean_dir():
    try:
        os.mkdir(TMP)
    except OSError:
        pass
    for name in os.listdir(TMP):
        os.remove(TMP + "/" + name)
    sd.CACHE_DIR = TMP
    sd._memo = {}
    sd._next_build_ms = None
    sd._partial = None


def write_month_files(fixture, year):
    """Write the cache files that manage_cache would have made from this year's API data."""
    for month in range(1, 13):
        days = {k[5:]: v for k, v in fixture.items() if int(k[5:7]) == month}
        with open(sd._path(month, year), "w") as f:
            f.write(json.dumps({"year": year, "days": days}))


def run(coro):
    try:
        coro.send(None)
    except StopIteration:
        pass


class FakeResponse:
    status_code = 200

    def __init__(self, url):
        q = dict(p.split("=") for p in url.split("?")[1].split("&"))
        a, b = int(q["date_start"][-2:]), int(q["date_end"][-2:])
        self.body = {"results": [{"sunrise": "6:00:00 AM", "sunset": "6:00:00 PM", "utc_offset": -300}
                                 for _ in range(a, b + 1)]}

    def json(self):
        return self.body

    def close(self):
        pass


class FakeRequests:
    def __init__(self):
        self.urls, self.fail = [], False

    def get(self, url):
        self.urls.append(url)
        if self.fail:
            raise OSError("no network")
        return FakeResponse(url)


class TimeHelperTests(unittest.TestCase):
    def test_offsets_around_clock_changes(self):
        self.assertEqual(offset_minutes(2026, 3, 7), -300)
        self.assertEqual(offset_minutes(2026, 3, 8), -240)   # DST starts that morning
        self.assertEqual(offset_minutes(2026, 7, 1), -240)
        self.assertEqual(offset_minutes(2026, 11, 1), -300)  # DST ends that morning
        self.assertEqual(offset_minutes(2027, 3, 13), -300)
        self.assertEqual(offset_minutes(2027, 3, 14), -240)

    def test_clock12_round_trips_through_parse_time(self):
        self.assertEqual(clock12(0), "12:00:00 AM")
        self.assertEqual(clock12(12 * 3600), "12:00:00 PM")
        self.assertEqual(clock12(16 * 3600 + 29 * 60 + 45), "4:29:45 PM")
        for s in (0, 59, 3600, 25403, 43200, 59385, 86399):
            self.assertEqual(parse_time(clock12(s)), s)

    def test_offsets_match_the_api_for_every_day(self):
        if not F2026:
            return
        for fixture in (F2026, F2027):
            for date, rec in fixture.items():
                y, m, d = int(date[:4]), int(date[5:7]), int(date[8:])
                self.assertEqual(offset_minutes(y, m, d), rec["utc_offset"])


class CalcTests(unittest.TestCase):
    def worst(self, elev):
        worst = 0
        for date, rec in F2026.items():
            y, m, d = int(date[:4]), int(date[5:7]), int(date[8:])
            rise, sett = sun_calc.local_seconds(y, m, d, LAT, LNG, rec["utc_offset"], elev)
            worst = max(worst, abs(rise - parse_time(rec["sunrise"])), abs(sett - parse_time(rec["sunset"])))
        return worst

    def test_matches_api_all_year_with_elevation(self):
        if F2026:
            self.assertTrue(self.worst(ELEV) <= 20)

    def test_matches_api_all_year_at_sea_level(self):
        if F2026:
            self.assertTrue(self.worst(0) <= 100)

    def test_polar_day_has_no_sunrise(self):
        self.assertEqual(sun_calc.local_seconds(2026, 6, 21, 80.0, 0.0, 0), (None, None))

    def test_sunset_after_utc_midnight_wraps_to_local_evening(self):
        rise, sett = sun_calc.local_seconds(2026, 6, 21, LAT, LNG, -240, ELEV)
        self.assertTrue(4 * 3600 < rise < 6 * 3600)
        self.assertTrue(19 * 3600 < sett < 21 * 3600)


class CacheTests(unittest.TestCase):
    def setUp(self):
        clean_dir()
        self.logs = []

    def test_last_years_files_give_this_years_times_including_dst_days(self):
        if not F2027:
            return
        write_month_files(F2026, 2026)
        worst, worst_day = 0, None
        for date, rec in F2027.items():
            y, m, d = int(date[:4]), int(date[5:7]), int(date[8:])
            got = sd.sun_for_date(y, m, d, LAT, LNG, ELEV)[date]
            self.assertEqual(got["source"], "cache 2026")
            err = max(abs(parse_time(got["sunrise"]) - parse_time(rec["sunrise"])),
                      abs(parse_time(got["sunset"]) - parse_time(rec["sunset"])))
            if err > worst:
                worst, worst_day = err, date
        # includes Mar 8-13 and Nov 1-6, where the clock change falls on different dates
        self.assertTrue(worst <= 30, f"{worst_day} is {worst}s off")

    def test_same_year_file_is_used_unchanged(self):
        if not F2026:
            return
        write_month_files(F2026, 2026)
        got = sd.sun_for_date(2026, 3, 8, LAT, LNG, ELEV)["2026-03-08"]
        self.assertEqual(parse_time(got["sunrise"]), parse_time(F2026["2026-03-08"]["sunrise"]))

    def test_no_file_uses_calculation_and_logs_once(self):
        got = sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV, self.logs.append)
        self.assertEqual(got["2026-12-05"]["source"], "calculated")
        self.assertEqual(len(self.logs), 1)
        self.assertTrue("using calculated times" in self.logs[0])

    def test_calculating_is_silent_when_no_cache_is_expected(self):
        # downloads off and no cache files on the board: calculating is the normal source
        got = sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV, self.logs.append, expect_cache=False)
        self.assertEqual(got["2026-12-05"]["source"], "calculated")
        self.assertEqual(self.logs, [])

    def test_missing_entry_still_warns_when_cache_files_exist(self):
        with open(sd._path(12, 2026), "w") as f:        # copied onto the board by hand, but no 12-05
            f.write(json.dumps({"year": 2026, "days": {}}))
        sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV, self.logs.append, expect_cache=False)
        self.assertEqual(len(self.logs), 1)
        self.assertTrue("using calculated times" in self.logs[0])

    def test_no_file_and_no_coordinates_gives_nothing(self):
        self.assertEqual(sd.sun_for_date(2026, 12, 5, None, None), {})

    def test_coordinates_as_text_still_calculate(self):
        got = sd.sun_for_date(2026, 12, 5, "40.741895", "-73.989308", "42")
        self.assertEqual(got["2026-12-05"]["source"], "calculated")

    def test_feb_29_missing_from_a_non_leap_file_is_calculated(self):
        if not F2026:
            return
        write_month_files(F2026, 2026)
        got = sd.sun_for_date(2028, 2, 29, LAT, LNG, ELEV)["2028-02-29"]
        self.assertEqual(got["source"], "calculated")

    def test_corrupt_file_is_logged_deleted_and_calculated(self):
        for bad in ("{ not json", "[]", '{"year": 2026}', '{"year": 2026, "days": {"12-05": {"sunrise": 5}}}'):
            clean_dir()
            self.logs = []
            with open(sd._path(12, 2026), "w") as f:
                f.write(bad)
            got = sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV, self.logs.append)
            self.assertEqual(got["2026-12-05"]["source"], "calculated")
            self.assertTrue(any("unusable" in l and "deleted" in l for l in self.logs))
            self.assertEqual(sd._cache_files(), {})

    def test_old_style_files_are_ignored_and_kept(self):
        with open(TMP + "/2026-12.json", "w") as f:
            f.write("{}")
        self.assertEqual(sd.cached_months(), 0)
        self.assertEqual(sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV)["2026-12-05"]["source"], "calculated")
        self.assertTrue("2026-12.json" in os.listdir(TMP))

    def test_newest_year_wins(self):
        for year, rise in ((2025, "6:00:00 AM"), (2026, "7:00:00 AM")):
            with open(sd._path(12, year), "w") as f:
                f.write(json.dumps({"year": year, "days": {"12-05": {"sunrise": rise, "sunset": "4:30:00 PM", "utc_offset": -300}}}))
        got = sd.sun_for_date(2026, 12, 5, LAT, LNG, ELEV)["2026-12-05"]
        self.assertEqual(got["sunrise"], "7:00:00 AM")
        self.assertEqual(got["source"], "cache 2026")


REAL_NOW_MS = sd._now_ms


class ManageCacheTests(unittest.TestCase):
    def setUp(self):
        clean_dir()
        self.logs = []
        self.fake = FakeRequests()
        sd.urequests = self.fake
        sd._timeout_ok = True
        sd.PAUSE_S = 0
        sd.DOWNLOAD_BUDGET_MS = 0            # most tests below: exactly one request per call
        sd._now_ms = REAL_NOW_MS

    def call(self, now):
        run(sd.manage_cache(now, LAT, LNG, self.logs.append))

    def names(self):
        return sorted(os.listdir(TMP))

    def call_until_idle(self, now, limit=400):
        """Call manage_cache the way the main loop does until it stops making requests.
        Returns the number of calls that made a request, and checks none made more than one."""
        busy = 0
        for _ in range(limit):
            before = len(self.fake.urls)
            self.call(now)
            made = len(self.fake.urls) - before
            self.assertTrue(made <= 1, "more than one request in a single call")
            if made == 0:
                return busy
            busy += 1
        self.fail("never became idle")

    def test_every_call_makes_at_most_one_request(self):
        # the main loop must get back to its door/temp/light checks after every request
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        self.call(now)
        self.assertEqual(len(self.fake.urls), 1)
        self.assertEqual(self.names(), [])               # a month takes several calls
        for _ in range(9):
            self.call(now)
        self.assertEqual(len(self.fake.urls), 10)
        self.assertEqual(self.names(), [])               # 31 days = 11 requests of 3 days
        self.call(now)
        self.assertEqual(self.names(), ["12-2026.json"])

    def test_fresh_board_fills_twelve_months(self):
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        busy = self.call_until_idle(now)
        self.assertEqual(self.names(), ["01-2027.json", "02-2027.json", "03-2027.json", "04-2027.json",
                                        "05-2027.json", "06-2027.json", "07-2027.json", "08-2027.json",
                                        "09-2027.json", "10-2027.json", "11-2027.json", "12-2026.json"])
        # 3 days per request: 31-day months need 11 requests, 30-day months 10, Feb 2027 (28 days) 10
        self.assertEqual(busy, 127)
        self.assertEqual(busy, len(self.fake.urls))
        self.assertEqual(sd.cached_months(), 12)
        sent = len(self.fake.urls)
        self.call(now)
        self.assertEqual(len(self.fake.urls), sent)       # everything current: no requests

    def test_current_month_is_downloaded_first(self):
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        for _ in range(11):
            self.call(now)
        self.assertEqual(self.names(), ["12-2026.json"])

    def test_files_hold_the_year_and_only_needed_fields(self):
        for _ in range(11):
            self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        with open(sd._path(12, 2026)) as f:
            doc = json.load(f)
        self.assertEqual(doc["year"], 2026)
        self.assertEqual(len(doc["days"]), 31)
        self.assertEqual(sorted(doc["days"]["12-05"].keys()), ["sunrise", "sunset", "utc_offset"])

    def test_next_year_replaces_only_the_month_that_comes_into_range(self):
        for m in range(1, 12):
            with open(sd._path(m, 2027), "w") as f:
                f.write(json.dumps({"year": 2027, "days": {}}))
        with open(sd._path(12, 2026), "w") as f:
            f.write(json.dumps({"year": 2026, "days": {}}))
        self.call((2026, 12, 20, 0, 0, 0, 0, 0))          # all current
        self.assertEqual(len(self.fake.urls), 0)
        self.assertEqual(self.call_until_idle((2027, 1, 3, 0, 0, 0, 0, 0)), 11)   # December 2027 enters
        self.assertTrue("12-2027.json" in self.names() and "12-2026.json" not in self.names())
        self.assertEqual(len(self.names()), 12)

    def test_older_file_is_deleted_once_the_newer_one_exists(self):
        # for example a reset between the download and the clean-up left both files behind
        for m, y in ((12, 2026), (12, 2027), (3, 2025), (3, 2026), (3, 2027), (7, 2026)):
            with open(sd._path(m, y), "w") as f:
                f.write(json.dumps({"year": y, "days": {}}))
        with open(TMP + "/2026-12.json", "w") as f:      # old-style file: not ours, left alone
            f.write("{}")
        self.call((2027, 1, 3, 0, 0, 0, 0, 0))
        names = self.names()
        self.assertTrue("12-2026.json" not in names and "12-2027.json" in names)
        self.assertTrue("03-2025.json" not in names and "03-2026.json" not in names and "03-2027.json" in names)
        self.assertTrue("07-2026.json" in names)         # no newer July file yet: kept, however old
        self.assertTrue("2026-12.json" in names)

    def test_failed_download_keeps_the_old_file_and_backs_off(self):
        write_month_files({"2026-%02d-01" % m: {"sunrise": "6:00:00 AM", "sunset": "6:00:00 PM", "utc_offset": -300}
                           for m in range(1, 13)}, 2026)
        before = self.names()
        self.fake.fail = True
        now = (2026, 12, 5, 0, 0, 0, 0, 0)               # Jan..Nov 2027 are stale (2026 files)
        self.call(now)
        self.assertEqual(self.names(), before)           # nothing lost
        self.assertTrue(any("[ERROR] Sun cache 2027/1 failed" in l for l in self.logs))
        n = len(self.fake.urls)
        self.call(now)
        self.assertEqual(len(self.fake.urls), n)         # backing off
        self.assertEqual(sd.sun_for_date(2026, 12, 1, LAT, LNG)["2026-12-01"]["source"], "cache 2026")

    def test_download_resumes_where_it_failed(self):
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        for _ in range(4):
            self.call(now)                                # days 1-12 fetched
        self.fake.fail = True
        self.call(now)                                    # 5th request fails
        self.assertEqual(len(self.fake.urls), 5)
        self.fake.fail = False
        sd._next_build_ms = sd.time.ticks_add(sd.time.ticks_ms(), -1)   # back-off over
        for _ in range(7):
            self.call(now)
        self.assertEqual(self.names(), ["12-2026.json"])
        self.assertEqual(len(self.fake.urls), 5 + 7)      # 4 + 7 = 11 successful requests, no restart
        with open(sd._path(12, 2026)) as f:
            self.assertEqual(len(json.load(f)["days"]), 31)

    def test_recovers_after_backoff(self):
        self.fake.fail = True
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        self.call(now)
        self.fake.fail = False
        sd._next_build_ms = sd.time.ticks_add(sd.time.ticks_ms(), -1)
        for _ in range(11):
            self.call(now)
        self.assertEqual(self.names(), ["12-2026.json"])
        self.assertTrue(sd._next_build_ms is None)

    def test_successful_download_resets_todays_memo(self):
        sd._memo = {0: ("2026-12-05", (LAT, LNG, 0), {})}
        for _ in range(10):
            self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertTrue(sd._memo != {})                   # not finished yet: still valid
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertEqual(sd._memo, {})

    def test_no_coordinates_no_requests(self):
        run(sd.manage_cache((2026, 12, 5, 0, 0, 0, 0, 0), None, None, self.logs.append))
        self.assertEqual(self.fake.urls, [])

    def pretend_clock(self, ms_per_request):
        """A clock that moves only when a request is made, so the time budget can be tested exactly."""
        clock = [1000]
        sd._now_ms = lambda: clock[0]

        class Timed(FakeRequests):
            def get(self, url):
                clock[0] += ms_per_request
                return FakeRequests.get(self, url)

        self.fake = Timed()
        sd.urequests = self.fake
        return clock

    def test_requests_follow_each_other_until_the_time_budget_is_used(self):
        self.pretend_clock(700)
        sd.DOWNLOAD_BUDGET_MS = 3000
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        self.call(now)
        self.assertEqual(len(self.fake.urls), 5)         # 700 ms each: stops once 3000 ms have passed (3500)
        self.call(now)
        self.assertEqual(len(self.fake.urls), 10)
        self.call(now)                                    # the 11th request finishes December, then time is up
        self.assertEqual(self.names()[:1], ["12-2026.json"])

    def test_slow_requests_end_the_pass_early(self):
        self.pretend_clock(5000)
        sd.DOWNLOAD_BUDGET_MS = 3000
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertEqual(len(self.fake.urls), 1)          # one 5 s request already used the whole budget

    def test_a_failure_ends_the_pass_at_once_and_backs_off(self):
        self.pretend_clock(100)
        sd.DOWNLOAD_BUDGET_MS = 3000
        self.fake.fail = True
        now = (2026, 12, 5, 0, 0, 0, 0, 0)
        self.call(now)
        self.assertEqual(len(self.fake.urls), 1)          # not 30 retries
        self.assertTrue(any("failed" in l for l in self.logs))
        self.call(now)
        self.assertEqual(len(self.fake.urls), 1)          # still backing off

    def test_with_time_to_spare_it_goes_on_to_the_next_month(self):
        self.pretend_clock(10)
        sd.DOWNLOAD_BUDGET_MS = 10 ** 9
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertEqual(len(self.names()), 12)           # the whole year in one pass
        self.assertEqual(len(self.fake.urls), 127)

    def test_a_realistic_board_fills_the_year_in_a_few_minutes_of_passes(self):
        # about 0.35 s per request + 0.2 s pause, 3 s budget, passes about 12 s apart (7 s sleep + checks)
        clock = self.pretend_clock(550)                   # request plus the pause, as one step
        sd.DOWNLOAD_BUDGET_MS = 3000
        passes = 0
        while True:
            before = len(self.fake.urls)
            self.call((2026, 12, 5, 0, 0, 0, 0, 0))
            if len(self.fake.urls) == before:
                break
            passes += 1
            self.assertTrue(passes < 100)
        self.assertEqual(len(self.names()), 12)
        self.assertTrue(passes <= 25, passes)             # was about 127 passes (20 minutes) before

    def test_timeout_is_passed_when_the_library_supports_it(self):
        seen = []

        class WithTimeout(FakeRequests):
            def get(self, url, timeout=None):
                seen.append(timeout)
                return FakeRequests.get(self, url)

        sd.urequests = WithTimeout()
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertEqual(seen, [sd.REQUEST_TIMEOUT_S])

    def test_old_library_without_timeout_still_works(self):
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))           # FakeRequests.get(url) has no timeout argument
        self.assertEqual(len(self.fake.urls), 1)
        self.assertTrue(sd._timeout_ok is False)
        self.call((2026, 12, 5, 0, 0, 0, 0, 0))
        self.assertEqual(len(self.fake.urls), 2)

    def test_whole_month_helper_still_works(self):
        self.assertTrue(sd.build_month_cache(2026, 12, LAT, LNG, self.logs.append))
        self.assertEqual(self.names(), ["12-2026.json"])
        self.assertEqual(len(self.fake.urls), 11)


class LoadSunDataTests(unittest.TestCase):
    def setUp(self):
        clean_dir()

    def test_tomorrow_is_a_different_day_and_is_remembered_separately(self):
        today = sd.load_sun_data(None, LAT, LNG, ELEV, False)
        tomorrow = sd.load_sun_data(None, LAT, LNG, ELEV, False, 1)
        self.assertEqual(len(tomorrow), 1)
        self.assertTrue(list(today.keys())[0] < list(tomorrow.keys())[0])
        self.assertTrue(sd.load_sun_data(None, LAT, LNG, ELEV, False, 1) is tomorrow)
        self.assertTrue(sd.load_sun_data(None, LAT, LNG, ELEV, False) is today)

    def test_next_day_rolls_over_months_years_and_leap_days(self):
        self.assertEqual(sd._next_day(2026, 12, 5), (2026, 12, 6))
        self.assertEqual(sd._next_day(2026, 12, 31), (2027, 1, 1))
        self.assertEqual(sd._next_day(2027, 2, 28), (2027, 3, 1))
        self.assertEqual(sd._next_day(2028, 2, 28), (2028, 2, 29))
        self.assertEqual(sd._next_day(2028, 2, 29), (2028, 3, 1))
        self.assertEqual(sd._next_day(2026, 4, 30), (2026, 5, 1))

    def test_one_answer_per_day(self):
        a = sd.load_sun_data(None, LAT, LNG, ELEV)
        self.assertTrue(sd.load_sun_data(None, LAT, LNG, ELEV) is a)   # memoised, no second lookup
        self.assertEqual(len(a), 1)
        only = list(a.values())[0]
        self.assertTrue(parse_time(only["sunrise"]) is not None)


if __name__ == "__main__":
    unittest.main()
