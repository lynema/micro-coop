import time, os, json, sys, urequests

CACHE_DIR = "sun_cache"

# --- SUNRISE/SUNSET ---
RETRY_DELAY_MS = 30 * 60 * 1000  # wait after a failed month build before trying again
DAYS_PER_REQUEST = 3
_next_build_ms = None

def days_in_month(year, month):
    if month == 2:
        return 29 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 28
    return 30 if month in (4, 6, 9, 11) else 31

def build_month_cache(year, month, lat, lng, log, feed=None):
    """Fetch sunrise/sunset for each day of the month. Returns True if the cache file was written."""
    sun_data = {}
    log(f"Bulding sunrise/sunset cache for {year}/{month}")
    path = f"{CACHE_DIR}/{year}-{month:02d}.json"
    try:
        last_day = days_in_month(year, month)
        for start in range(1, last_day + 1, DAYS_PER_REQUEST):
            if feed: feed()
            end = min(start + DAYS_PER_REQUEST - 1, last_day)
            start_str = f"{year:04d}-{month:02d}-{start:02d}"
            end_str = f"{year:04d}-{month:02d}-{end:02d}"
            url = f"https://api.sunrisesunset.io/json?lat={lat}&lng={lng}&date_start={start_str}&date_end={end_str}"
            r = urequests.get(url)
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
            for i, day_result in enumerate(results):
                sun_data[f"{year:04d}-{month:02d}-{start + i:02d}"] = day_result
            results = None
            time.sleep(0.3)
        # write to a temp file first so a reset mid-write can't leave a partial cache
        with open(path + ".tmp", 'w') as f:
            f.write(json.dumps(sun_data))
        os.rename(path + ".tmp", path)
        log(f"Wrote sunrise/sunset cache for {year}/{month}")
        return True
    except Exception as e:
        log(f"[ERROR] Sun cache {year}/{month} failed after {len(sun_data)} days: {e}")
        sys.print_exception(e)
        return False

_last_load_error = None

def load_sun_data(log=None):
    """This month's cache, or {} on any problem. With log, a new problem is logged once."""
    global _last_load_error
    fname = None
    try:
        now = time.localtime()
        fname = f"{CACHE_DIR}/{now[0]:04d}-{now[1]:02d}.json"
        with open(fname) as f:
            data = json.loads(f.read())
        _last_load_error = None
        return data
    except Exception as e:
        print(e)
        msg = f"{type(e).__name__}: {e}"
        if isinstance(e, ValueError) and fname:
            # Corrupt file: delete it so manage_cache rebuilds it (it only builds missing files)
            try:
                os.remove(fname)
                msg += " (corrupt cache file deleted, will be rebuilt)"
            except OSError:
                pass
        if log and msg != _last_load_error:
            log(f"[ERROR] Sun data load failed for {fname}: {msg}")
        _last_load_error = msg
        return {}

async def manage_cache(now, lat, lng, log, feed=None):
    global _next_build_ms
    if lat is None or lng is None:
        return  # config.json has no usable coordinates; config_check already warned at boot
    current_year = now[0]
    current_month = now[1]
    

    if CACHE_DIR not in os.listdir():
        os.mkdir(CACHE_DIR)

    for i in range(7):
        month = current_month + i
        year = current_year + (month - 1) // 12
        month = ((month - 1) % 12) + 1
        fname = f"{year}-{month:02d}.json"
        if fname not in os.listdir(CACHE_DIR):
            if _next_build_ms is not None and time.ticks_diff(time.ticks_ms(), _next_build_ms) < 0:
                break  # recent failure, back off
            if build_month_cache(year, month, lat, lng, log, feed):
                _next_build_ms = None
            else:
                _next_build_ms = time.ticks_add(time.ticks_ms(), RETRY_DELAY_MS)
            #only one month at a time to avoid watchdog issues
            break

    for fname in os.listdir(CACHE_DIR):
        try:
            y, m = map(int, fname.replace(".json", "").split("-"))
            age_months = (current_year - y) * 12 + (current_month - m)
            if age_months > 2:
                os.remove(f"{CACHE_DIR}/{fname}")
        except:
            continue
        
def max_cache_age_months(current_year, current_month):
    max_age = 0
    try:
        for fname in os.listdir(CACHE_DIR):
            try:
                y, m = map(int, fname.replace(".json", "").split("-"))
                age_months = (y - current_year) * 12 + (m - current_month)
                max_age = max(max_age, age_months)
            except Exception:
                continue
    finally:
        return max_age



if __name__ == "__main__":
    print(load_sun_data())
    year= 2026
    month = 2
    day = 2
    t = time.mktime((year, month, day, 0, 0, 0, 0, 0))
    tm = time.localtime(t)
    date_str = f"{tm[0]:04d}-{tm[1]:02d}-{tm[2]:02d}"
    print(date_str)
    print(build_month_cache(year,month,40.741895,-73.989308,print))
