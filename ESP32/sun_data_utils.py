"""Sunrise/sunset data: a month-by-month download cache, with a calculation as the fallback.

Cache files are sun_cache/MM-YYYY.json, one per month of the year. The year in the name is the
year the data was downloaded FOR. Files are never deleted by age. A month's file is replaced only
when that month comes up in the next 12 months and the file is for an earlier year, and only after
the new download succeeded. If a download keeps failing, the older file keeps being used.

An old year's file is still good: sunrise/sunset move about 25 s a year. Only daylight saving time
differs, so each record keeps its UTC offset and is shifted to the offset of the day it is used.
If there is no usable cache entry for today, the times are calculated (sun_calc.py).

Downloading (manage_cache) is on by default and is switched off with "sun_download": false in
config.json. The cache files can also be built on a PC and copied into sun_cache/ on the board.
"""
import time, os, json, sys, gc, urequests
import sun_calc
from time_utils import parse_time, offset_minutes, clock12

CACHE_DIR = "sun_cache"
LOOKAHEAD_MONTHS = 12          # current month plus the 11 after it
RETRY_DELAY_MS = 30 * 60 * 1000  # wait after a failed month download before trying again
DAYS_PER_REQUEST = 3
DOWNLOAD_BUDGET_MS = 3000      # how long one main-loop pass may keep downloading before the checks run again
PAUSE_S = 0.2                  # between requests, to be gentle on the API
REQUEST_TIMEOUT_S = 10         # used only if the HTTP library accepts a timeout
_next_build_ms = None
_partial = None                # month being downloaded: {"year", "month", "days", "next"}
_memo = {}                     # days_ahead -> (date, (lat, lng, elev), result): each answer is computed once a day


def days_in_month(year, month):
    if month == 2:
        return 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28
    return 30 if month in (4, 6, 9, 11) else 31


# --- cache files -------------------------------------------------------------------------------

def _path(month, year):
    return f"{CACHE_DIR}/{month:02d}-{year:04d}.json"


def _cache_files():
    """{month: [year, ...]} for the files in CACHE_DIR, newest year first. Other names are ignored
    (this also skips the old YYYY-MM.json files from earlier versions)."""
    found = {}
    try:
        names = os.listdir(CACHE_DIR)
    except OSError:
        return found
    for name in names:
        try:
            m, y = name.replace(".json", "").split("-")
            m, y = int(m), int(y)
        except ValueError:
            continue
        if name.endswith(".json") and 1 <= m <= 12 and y >= 2000:
            found.setdefault(m, []).append(y)
    for m in found:
        found[m].sort(reverse=True)
    return found


def _remove_superseded():
    """Delete a month's file when a file for a later year exists for the same month.
    The only file for a month is never deleted, however old it is."""
    for month, years in _cache_files().items():
        for old_year in years[1:]:  # years is newest first
            try:
                os.remove(_path(month, old_year))
            except OSError:
                pass


def cached_months():
    """How many of the 12 months have a cache file."""
    return len(_cache_files())


_timeout_ok = True


def _get(url):
    """urequests.get with a timeout when this version of the library has one (the old urequests
    does not, and then a server that stalls would block the whole loop until the watchdog resets)."""
    global _timeout_ok
    if _timeout_ok:
        try:
            return urequests.get(url, timeout=REQUEST_TIMEOUT_S)
        except TypeError:
            _timeout_ok = False  # this library has no timeout argument
    return urequests.get(url)


def build_month_step(year, month, lat, lng, log, feed=None):
    """Make ONE web request (3 days) towards the month's file, so the main loop can go on running
    its checks between requests. Progress is kept in RAM and resumed after a failure.
    Returns "more" (call again), "done" (file written) or "failed"."""
    global _memo, _partial
    if _partial is None or _partial["year"] != year or _partial["month"] != month:
        _partial = {"year": year, "month": month, "days": {}, "next": 1}
        log(f"Building sunrise/sunset cache for {year}/{month}")
    days, start = _partial["days"], _partial["next"]
    try:
        if feed: feed()
        last_day = days_in_month(year, month)
        end = min(start + DAYS_PER_REQUEST - 1, last_day)
        start_str = f"{year:04d}-{month:02d}-{start:02d}"
        end_str = f"{year:04d}-{month:02d}-{end:02d}"
        url = f"https://api.sunrisesunset.io/json?lat={lat}&lng={lng}&date_start={start_str}&date_end={end_str}"
        gc.collect()  # the TLS handshake for this HTTPS request needs a large block of free memory
        r = _get(url)
        try:
            if r.status_code != 200:
                raise Exception(f"HTTP {r.status_code} for {start_str}..{end_str}")
            results = r.json()['results']
        finally:
            r.close()
        if isinstance(results, dict):  # a one-day range may come back as a single object
            results = [results]
        if not results or len(results) != end - start + 1:
            raise Exception(f"unexpected result for {start_str}..{end_str}")
        for i, res in enumerate(results):
            day = start + i
            # keep only what is used; the files are kept for a year now
            days[f"{month:02d}-{day:02d}"] = {
                "sunrise": res["sunrise"], "sunset": res["sunset"],
                "utc_offset": res.get("utc_offset", offset_minutes(year, month, day)),
            }
        results = None
        _partial["next"] = end + 1
        if end < last_day:
            return "more"
        # write to a temp file first so a reset mid-write can't leave a partial cache
        path = _path(month, year)
        with open(path + ".tmp", 'w') as f:
            f.write(json.dumps({"year": year, "days": days}))
        os.rename(path + ".tmp", path)
        _partial = None
        _remove_superseded()
        _memo = {}
        log(f"Wrote sunrise/sunset cache for {year}/{month}")
        return "done"
    except Exception as e:
        log(f"[ERROR] Sun cache {year}/{month} failed at day {start} ({len(days)} days kept): {type(e).__name__}: {e}")
        sys.print_exception(e)
        return "failed"


def build_month_cache(year, month, lat, lng, log, feed=None):
    """Download a whole month in one go (blocking). Returns True if the file was written.
    The main loop uses build_month_step instead."""
    while True:
        result = build_month_step(year, month, lat, lng, log, feed)
        if result != "more":
            return result == "done"
        time.sleep(PAUSE_S)


def _now_ms():
    return time.ticks_ms()  # its own function so the tests can give it a pretend clock


def _next_due(now):
    """(year, month) of the first month in the lookahead window whose file is missing or is for an
    earlier year, or None when everything is stored."""
    have = _cache_files()
    for i in range(LOOKAHEAD_MONTHS):
        month = (now[1] - 1 + i) % 12 + 1
        year = now[0] + (now[1] - 1 + i) // 12
        if not (have.get(month) and have[month][0] >= year):
            return year, month
    return None


async def manage_cache(now, lat, lng, log, feed=None):
    """Download towards the first month that is missing or for an earlier year. Requests follow
    each other for up to DOWNLOAD_BUDGET_MS, then this returns so the main loop can run its door,
    light and temperature checks; a failed request stops it at once and waits RETRY_DELAY_MS.
    (Before, it made one request per call, which took about 100 s a month on the board.)"""
    global _next_build_ms
    if lat is None or lng is None:
        return  # config.json has no usable coordinates; config_check already warned at boot
    try:
        os.mkdir(CACHE_DIR)
    except OSError:
        pass  # already there
    started = _now_ms()
    while True:
        _remove_superseded()  # also cleans up if a reset interrupted the clean-up after a download
        due = _next_due(now)
        if due is None:
            return
        if _next_build_ms is not None and time.ticks_diff(time.ticks_ms(), _next_build_ms) < 0:
            return  # recent failure, back off
        result = build_month_step(due[0], due[1], lat, lng, log, feed)
        if result == "failed":
            _next_build_ms = time.ticks_add(time.ticks_ms(), RETRY_DELAY_MS)
            return
        _next_build_ms = None
        if time.ticks_diff(_now_ms(), started) >= DOWNLOAD_BUDGET_MS:
            return  # time is up: back to the checks, carry on next pass
        time.sleep(PAUSE_S)  # be gentle on the API between requests


# --- today's times ---------------------------------------------------------------------------

def _shift(time_str, shift_s):
    secs = parse_time(time_str)
    return None if secs is None else clock12(secs + shift_s)


def _from_cache(year, month, day, log):
    """(sunrise, sunset, data_year) from the newest file for this month, or None."""
    years = _cache_files().get(month)
    if not years:
        return None
    path = _path(month, years[0])
    try:
        with open(path) as f:
            doc = json.load(f)
        rec = doc["days"].get(f"{month:02d}-{day:02d}")
        if rec is None:
            return None  # for example Feb 29 when the file is from a non-leap year
        # the record has the clock time of the year it was downloaded for: move it to today's offset
        shift = (offset_minutes(year, month, day) - rec["utc_offset"]) * 60
        rise, sett = _shift(rec["sunrise"], shift), _shift(rec["sunset"], shift)
        if rise is None or sett is None:
            return None
        return rise, sett, years[0]
    except OSError:
        return None
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        # corrupt or wrongly shaped file: remove it so manage_cache downloads it again
        if log:
            log(f"[ERROR] Sun cache {path} unusable ({type(e).__name__}: {e}), deleted, will be rebuilt")
        try:
            os.remove(path)
        except OSError:
            pass
        return None


def _calculated(year, month, day, lat, lng, elev):
    try:
        lat, lng, elev = float(lat), float(lng), float(elev or 0)
    except (TypeError, ValueError):
        return None
    rise, sett = sun_calc.local_seconds(year, month, day, lat, lng, offset_minutes(year, month, day), elev)
    if rise is None:
        return None
    return clock12(rise), clock12(sett)


def sun_for_date(year, month, day, lat=None, lng=None, elev=0, log=None, expect_cache=True):
    """{'YYYY-MM-DD': {'sunrise': '7:03:20 AM', 'sunset': ..., 'source': ...}}, or {} if neither
    the cache nor the calculation can supply it. Calculating is only worth a warning when a cache
    was expected: downloads are switched on, or cache files exist on the board."""
    date_str = f"{year:04d}-{month:02d}-{day:02d}"
    hit = _from_cache(year, month, day, log)
    if hit:
        return {date_str: {"sunrise": hit[0], "sunset": hit[1], "source": f"cache {hit[2]}"}}
    calc = _calculated(year, month, day, lat, lng, elev) if lat is not None and lng is not None else None
    if calc:
        if log and (expect_cache or _cache_files()):
            log(f"[WARN] No cached sun times for {date_str}, using calculated times")
        return {date_str: {"sunrise": calc[0], "sunset": calc[1], "source": "calculated"}}
    return {}


def _next_day(year, month, day):
    if day < days_in_month(year, month):
        return year, month, day + 1
    if month < 12:
        return year, month + 1, 1
    return year + 1, 1, 1


def load_sun_data(log=None, lat=None, lng=None, elev=0, expect_cache=True, days_ahead=0):
    """Sun data for today (days_ahead=0) or tomorrow (days_ahead=1), see sun_for_date.
    Each answer is computed once a day; a new download resets them."""
    global _memo
    now = time.localtime()
    y, m, d = now[0], now[1], now[2]
    for _ in range(days_ahead):
        y, m, d = _next_day(y, m, d)
    date_str = f"{y:04d}-{m:02d}-{d:02d}"
    key = (lat, lng, elev)
    hit = _memo.get(days_ahead)
    if hit and hit[0] == date_str and hit[1] == key:
        return hit[2]
    data = sun_for_date(y, m, d, lat, lng, elev, log, expect_cache)
    _memo[days_ahead] = (date_str, key, data)
    return data
