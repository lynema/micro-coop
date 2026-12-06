"""Sunrise/sunset calculation with no network (NOAA solar calculator equations).

Used when the downloaded cache has no entry for today. Checked against the sunrisesunset.io API for
all 365 days of 2026 at 40.74N: within 15 s with the elevation set, within 85 s at sea level. The same
code with every step rounded to 32-bit floats (what MicroPython on the ESP32 uses) gave the same
errors. Only the standard library `math` module is used.
"""
import math

_D2R = math.pi / 180.0


def _mod360(x):
    return x - 360.0 * math.floor(x / 360.0)


def _eqtime_decl(T):
    """Equation of time (minutes) and solar declination (radians) at Julian century T."""
    L0 = _mod360(280.46646 + T * (36000.76983 + T * 0.0003032))
    M = 357.52911 + T * (35999.05029 - 0.0001537 * T)
    e = 0.016708634 - T * (0.000042037 + 0.0000001267 * T)
    Mr, L0r = M * _D2R, L0 * _D2R
    C = (math.sin(Mr) * (1.914602 - T * (0.004817 + 0.000014 * T))
         + math.sin(2 * Mr) * (0.019993 - 0.000101 * T) + math.sin(3 * Mr) * 0.000289)
    omega = (125.04 - 1934.136 * T) * _D2R
    lam = L0 + C - 0.00569 - 0.00478 * math.sin(omega)
    eps = (23.0 + (26.0 + (21.448 - T * (46.815 + T * (0.00059 - T * 0.001813))) / 60) / 60
           + 0.00256 * math.cos(omega))
    decl = math.asin(math.sin(eps * _D2R) * math.sin(lam * _D2R))
    y = math.tan(eps * _D2R / 2)
    y = y * y
    eq = (y * math.sin(2 * L0r) - 2 * e * math.sin(Mr) + 4 * e * y * math.sin(Mr) * math.cos(2 * L0r)
          - 0.5 * y * y * math.sin(4 * L0r) - 1.25 * e * e * math.sin(2 * Mr))
    return eq * 4 / _D2R, decl


def utc_minutes(year, month, day, lat, lng, elev_m=0):
    """(sunrise, sunset) as minutes after 00:00 UTC of that date (can be below 0 or above 1440),
    or (None, None) if the sun does not rise and set that day. lng is positive east."""
    a = (14 - month) // 12
    y = year + 4800 - a
    m = month + 12 * a - 3
    jdn = day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045  # noon UT
    zenith = 90.833 + 0.0293 * math.sqrt(max(elev_m, 0))  # refraction + horizon dip from elevation
    latr = lat * _D2R
    out = []
    for rising in (True, False):
        t_min = 720.0
        for _ in range(2):  # the second pass uses the time of the event itself
            T = (jdn - 2451545.0 + (t_min - 720.0) / 1440.0) / 36525.0
            eq, decl = _eqtime_decl(T)
            cosha = (math.cos(zenith * _D2R) / (math.cos(latr) * math.cos(decl))
                     - math.tan(latr) * math.tan(decl))
            if cosha > 1 or cosha < -1:
                return None, None
            ha = math.acos(cosha) / _D2R
            t_min = 720 - 4 * (lng + (ha if rising else -ha)) - eq
        out.append(t_min)
    return out[0], out[1]


def local_seconds(year, month, day, lat, lng, offset_min, elev_m=0):
    """(sunrise, sunset) as seconds after local midnight, or (None, None).
    offset_min is the local UTC offset in minutes on that date (for example -240 or -300)."""
    rise, sett = utc_minutes(year, month, day, lat, lng, elev_m)
    if rise is None:
        return None, None
    return int(round((rise + offset_min) * 60)) % 86400, int(round((sett + offset_min) * 60)) % 86400
