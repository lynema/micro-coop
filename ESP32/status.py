"""What the door, light and heat are doing now and what they will do next (top of the web page).

Pure functions, no hardware imports, so they run on a PC (see status_test.py). They follow the rules
that drive the hardware: door.auto_check (through open_start_sec / close_start_sec), the light rules
day_spans and light_decision (which main.auto_light_check uses too, so the page and the relay cannot
disagree) and the heat thresholds in main.auto_temp_check.

"today" and "tomorrow" are (sunrise_sec, sunset_sec) tuples, or None when there is no sun data.
"""
from door import auto_check, open_start_sec, close_start_sec
from time_utils import clock12

DAY = 86400
DOOR_NAMES = {
    "open": "Open", "close": "Closed", "opening": "Opening", "closing": "Closing",
    "stopped": "Unknown", "openblocked": "Blocked while opening", "closeblocked": "Blocked while closing",
}


# --- wording ---------------------------------------------------------------------------------

def short_clock(sec):
    """Second of the day -> '6:42 PM' (clock12 without the seconds)."""
    c = clock12(sec)
    return c[:-6] + c[-3:]


def in_text(seconds):
    """Seconds from now -> 'in 40s', 'in 25m', 'in 1h 14m'."""
    s = int(seconds)
    if s < 60:
        return f"in {max(s, 0)}s"
    if s < 3600:
        return f"in {s // 60}m"
    return f"in {s // 3600}h {(s % 3600) // 60}m"


def when_text(at_sec, day_offset, now_sec):
    """'at 6:42 PM (in 1h 14m)' or 'tomorrow at 6:53 AM (in 12h 11m)'."""
    wait = day_offset * DAY + at_sec - now_sec
    return ("tomorrow at " if day_offset else "at ") + short_clock(at_sec) + " (" + in_text(wait) + ")"


def _num(x):
    """20 -> '20', 20.0 -> '20', 34.5 -> '34.5'"""
    return str(int(x)) if x == int(x) else f"{x:.1f}"


# --- door ------------------------------------------------------------------------------------

def door_next(now_sec, today, tomorrow, failsafe, max_closed_to_open, max_open_to_closed, padding_fn,
              kind=None):
    """The next scheduled door move: ('open' or 'close', second_of_day, day_offset), or None.
    kind="open" or "close" asks only for that move, which is what matters once the door is already
    closed or open; without it the next move of either kind is returned."""
    def moves(day):
        if day is None:
            return None
        sunrise, sunset = day
        return (open_start_sec(sunrise, failsafe, max_closed_to_open),
                close_start_sec(sunset + padding_fn(sunset), failsafe, max_open_to_closed))
    t, n = moves(today), moves(tomorrow)
    if kind in (None, "open"):
        opens = []
        if t and now_sec < t[0]:
            opens.append(("open", t[0], 0))
        if n:
            opens.append(("open", n[0], 1))
    else:
        opens = []
    if kind in (None, "close"):
        closes = []
        if t and now_sec < t[1]:
            closes.append(("close", t[1], 0))
        if n:
            closes.append(("close", n[1], 1))
    else:
        closes = []
    found = opens + closes
    if not found:
        return None
    best = found[0]
    for item in found[1:]:
        if (item[2], item[1]) < (best[2], best[1]):
            best = item
    return best


def door_status(door_state, now_sec, today, tomorrow, failsafe, max_closed_to_open, max_open_to_closed,
                padding_fn):
    """(state_text, next_text, css_class). Pass the failsafe times as today/tomorrow when there is no
    sun data and failsafe is on: that is what the door actually follows then."""
    text = DOOR_NAMES.get(door_state, door_state)
    moving = door_state in ("opening", "closing")
    if moving:
        cls = "s-amber"
    elif door_state == "open":
        cls = "s-green"
    elif door_state in ("stopped", "openblocked", "closeblocked"):
        cls = "s-red"
    else:
        cls = ""
    if today is not None and not moving:
        want = auto_check(now_sec, today[0], today[1] + padding_fn(today[1]), failsafe,
                          max_closed_to_open, max_open_to_closed)
        if want and want[0] != door_state:
            return text, "Will " + want[0] + " at the next check", cls   # due now
    # an open door can only close next, a closed one only open; anything else: whichever comes first
    kind = "close" if door_state == "open" else ("open" if door_state == "close" else None)
    nxt = door_next(now_sec, today, tomorrow, failsafe, max_closed_to_open, max_open_to_closed, padding_fn, kind)
    if nxt is None:
        return text, "No schedule: no sun data and failsafe is off", cls
    return text, ("Opens " if nxt[0] == "open" else "Closes ") + when_text(nxt[1], nxt[2], now_sec), cls


# --- light -----------------------------------------------------------------------------------
# Two rules decide when the light is on:
#   1. A minimum amount of light a day (the "sun_seconds" setting): natural daylight plus the lamp,
#      with the lamp's share split evenly between before sunrise and after sunset.
#   2. Whenever the door is open (not shut) and it is dark: the chickens must not be in the dark
#      with the door open. The door opens up to 10 minutes before sunrise (earlier with failsafe)
#      and closes some time after sunset, so this can add light beyond the minimum.

DOOR_NOT_SHUT = ("open", "opening", "closing", "openblocked", "closeblocked")


def light_windows(sunrise, sunset, desired):
    """The lamp's share of the minimum-light rule: ((start, end), (start, end)) in seconds, or None
    when the natural daylight already reaches `desired`. The missing time is split evenly: half before
    sunrise, half after sunset, so natural daylight plus lamp is `desired` (rounded up to a second)."""
    actual = sunset - sunrise
    if actual >= desired:
        return None
    extension = (desired - actual + 1) // 2
    return (sunrise - extension, sunrise + 300), (sunset - 300, sunset + extension)


def day_spans(day, desired, failsafe, max_closed_to_open, max_open_to_closed, padding_fn):
    """Every span of the day when the light is wanted: the minimum-light windows, plus the dark time
    while the door is scheduled to be open (from the door's open time to sunrise, and from sunset to
    the door's close time). Sorted, with overlapping spans merged. `day` is (sunrise, sunset)."""
    sunrise, sunset = day
    spans = []
    windows = light_windows(sunrise, sunset, desired)
    if windows:
        spans.extend(windows)
    door_opens = open_start_sec(sunrise, failsafe, max_closed_to_open)
    door_closes = close_start_sec(sunset + padding_fn(sunset), failsafe, max_open_to_closed)
    if door_opens < sunrise:
        spans.append((door_opens, sunrise))
    if door_closes > sunset:
        spans.append((sunset, door_closes))
    spans.sort()
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def light_decision(now_sec, is_on, spans, auto_on, door_open_dark):
    """What the light check should do right now: (action, log_message).
    spans comes from day_spans (None or empty when there is no light needed); door_open_dark is True
    when the door is not shut and it is dark right now. auto_on says whether the light check itself
    switched the light on (not someone by hand), so the log can say why it is switching it off.
    action is "on", "off" or None (nothing to do, message None)."""
    current = None
    for start, end in (spans or ()):
        if start <= now_sec < end:
            current = (start, end)
    if current is not None or door_open_dark:
        if is_on:
            return None, None
        if current is not None:
            part = "morning" if now_sec < 12 * 3600 else "evening"
            return "on", "Light on: " + part + " light until " + short_clock(min(current[1], DAY))
        return "on", "Light on: the door is open and it is dark"
    if not is_on:
        return None, None
    if auto_on:
        return "off", "Light off: its scheduled time is over"
    return "off", "Light off: it was switched on by hand outside its scheduled times"


def light_next(now_sec, is_on, today_spans, tomorrow_spans):
    """The next light change: ('on' or 'off', second_of_day, day_offset), or None if the light will not
    be needed today or tomorrow. A second_of_day at or before now means the next check does it."""
    if is_on:
        for start, end in (today_spans or ()):
            if start <= now_sec < end:
                return ("off", min(end, DAY), 0)
        return ("off", now_sec, 0)                       # on, but outside its spans: switched off next check
    for start, end in (today_spans or ()):
        if start <= now_sec < end:
            return ("on", now_sec, 0)                    # off, but inside a span: switched on next check
        if start > now_sec:
            return ("on", start, 0)
    if tomorrow_spans:
        return ("on", max(tomorrow_spans[0][0], 0), 1)
    return None


def light_status(is_on, now_sec, today, tomorrow, desired, door_state, failsafe, max_closed_to_open,
                 max_open_to_closed, padding_fn):
    """(state_text, next_text, css_class)"""
    def spans(day):
        return None if day is None else day_spans(day, desired, failsafe, max_closed_to_open,
                                                  max_open_to_closed, padding_fn)
    state = "ON" if is_on else "OFF"
    cls = "s-amber" if is_on else ""
    if today is None:
        return state, "No sun data: the light stays off", cls
    today_spans, tomorrow_spans = spans(today), spans(tomorrow)
    door_open_dark = door_state in DOOR_NOT_SHUT and (now_sec < today[0] or now_sec >= today[1])
    in_span = any(start <= now_sec < end for start, end in today_spans)
    if door_open_dark and not in_span:
        # the door is open in the dark outside the planned times: the light follows the door
        return state, ("Stays on while the door is open" if is_on else "Turns on at the next check, the door is open"), cls
    nxt = light_next(now_sec, is_on, today_spans, tomorrow_spans)
    if nxt is None:
        return state, "Not needed today or tomorrow: the days are long enough", cls
    verb = "Turns on " if nxt[0] == "on" else "Turns off "
    if nxt[2] == 0 and nxt[1] <= now_sec:
        return state, verb[:-1] + " at the next check", cls
    return state, verb + when_text(nxt[1], nxt[2], now_sec), cls


# --- heat ------------------------------------------------------------------------------------

def heat_status(temp_f, age_s, is_on, toggle_temp, has_sensor):
    """(temperature_text, state_text, next_text, age_text, css_class). The heat follows the temperature,
    not the clock: on below toggle_temp, then off again above toggle_temp + 5."""
    state = "Heat ON" if is_on else "Heat OFF"
    cls = "s-orange" if is_on else ""
    if not has_sensor:
        return "No sensor", state, "Without a temperature sensor the heat only switches by hand", "", cls
    if is_on:
        nxt = "turns off above " + _num(toggle_temp + 5) + "°F"
    else:
        nxt = "turns on below " + _num(toggle_temp) + "°F"
    if temp_f is None:
        return "No reading", state, nxt, "", cls
    age = ""
    if age_s is not None:
        age = "read " + (f"{age_s}s" if age_s < 60 else f"{age_s // 60}m") + " ago"
    return f"{temp_f:.1f}°F", state, nxt, age, cls


# --- everything the page needs ----------------------------------------------------------------

def build(now_sec, door_state, light_on, heat_on, temp_f, temp_age_s, has_temp_sensor,
          today, tomorrow, door_fallback, failsafe, max_closed_to_open, max_open_to_closed,
          desired_daylight, toggle_temp, padding_fn):
    """The strings for the three status cards at the top of the page."""
    door_today = today if today is not None else door_fallback
    door_tomorrow = tomorrow if tomorrow is not None else door_fallback
    d = door_status(door_state, now_sec, door_today, door_tomorrow, failsafe,
                    max_closed_to_open, max_open_to_closed, padding_fn)
    l = light_status(light_on, now_sec, today, tomorrow, desired_daylight, door_state, failsafe,
                     max_closed_to_open, max_open_to_closed, padding_fn)
    h = heat_status(temp_f, temp_age_s, heat_on, toggle_temp, has_temp_sensor)
    return {
        "s_door": d[0], "s_door_next": d[1], "s_door_cls": d[2],
        "s_light": l[0], "s_light_next": l[1], "s_light_cls": l[2],
        "s_heat_temp": h[0], "s_heat": h[1], "s_heat_next": h[2], "s_heat_age": h[3], "s_heat_cls": h[4],
    }
