"""Run on a PC from the ESP32 folder:  python3 status_test.py   or   micropython status_test.py

Checks the door/light/heat status cards. The most important tests compare the status code with the
code that really drives the hardware: door.auto_check for the door, and the original light formula
for the light (main.auto_light_check now takes its windows from status.light_windows).
"""
import json
import unittest
import status as st
from door import auto_check
from time_utils import parse_time

C2O, O2C = 7 * 3600, 22 * 3600 + 30 * 60          # the failsafe times in main.py
HOUR = 3600


def padding(sunset):                                 # main.get_sunset_padding_time
    return (O2C - sunset) * .33 if sunset < O2C else 0


def old_light_is_on(now, sunrise, sunset, desired, pad):
    """The light rule exactly as main.auto_light_check had it written inline before."""
    actual = sunset - sunrise
    if actual >= desired:
        return False
    extension = (desired - actual) // 2
    return ((sunrise - extension <= now < sunrise + 300) or
            (sunset - 300 <= now < sunset + extension + pad))


def hms(h, m=0, s=0):
    return h * 3600 + m * 60 + s


# a typical December day in New York
DEC_TODAY = (hms(7, 3, 20), hms(16, 29, 45))
DEC_TOMORROW = (hms(7, 4, 5), hms(16, 29, 40))
SUMMER = (hms(5, 25), hms(20, 31))


class WordingTests(unittest.TestCase):
    def test_short_clock(self):
        self.assertEqual(st.short_clock(hms(18, 42, 9)), "6:42 PM")
        self.assertEqual(st.short_clock(0), "12:00 AM")
        self.assertEqual(st.short_clock(hms(12, 5)), "12:05 PM")
        self.assertEqual(st.short_clock(hms(7, 3, 59)), "7:03 AM")

    def test_in_text(self):
        self.assertEqual(st.in_text(0), "in 0s")
        self.assertEqual(st.in_text(-4), "in 0s")
        self.assertEqual(st.in_text(59), "in 59s")
        self.assertEqual(st.in_text(60), "in 1m")
        self.assertEqual(st.in_text(25 * 60 + 40), "in 25m")
        self.assertEqual(st.in_text(3600), "in 1h 0m")
        self.assertEqual(st.in_text(4440), "in 1h 14m")
        self.assertEqual(st.in_text(12 * 3600 + 11 * 60), "in 12h 11m")

    def test_when_text(self):
        self.assertEqual(st.when_text(hms(18, 42), 0, hms(17, 28)), "at 6:42 PM (in 1h 14m)")
        self.assertEqual(st.when_text(hms(6, 53), 1, hms(18, 42)), "tomorrow at 6:53 AM (in 12h 11m)")

    def test_numbers_without_a_trailing_zero(self):
        self.assertEqual(st._num(20), "20")
        self.assertEqual(st._num(20.0), "20")
        self.assertEqual(st._num(34.5), "34.5")
        self.assertEqual(st._num(-3), "-3")


class DoorTests(unittest.TestCase):
    def status(self, state, now, today=DEC_TODAY, tomorrow=DEC_TOMORROW, failsafe=True):
        return st.door_status(state, now, today, tomorrow, failsafe, C2O, O2C, padding)

    def test_open_door_by_day_shows_when_it_closes(self):
        text, nxt, cls = self.status("open", hms(12))
        self.assertEqual((text, cls), ("Open", "s-green"))
        # sunset 4:29:45 PM + padding 1h57m + 10 minutes
        self.assertTrue(nxt.startswith("Closes at 6:"), nxt)
        self.assertTrue("(in " in nxt)

    def test_closed_door_before_sunrise_shows_when_it_opens(self):
        text, nxt, cls = self.status("close", hms(3))
        self.assertEqual((text, cls), ("Closed", ""))
        self.assertEqual(nxt, "Opens at 6:50 AM (in 3h 50m)")        # failsafe 7:00 is earlier than sunrise 7:03

    def test_closed_door_at_night_shows_tomorrow(self):
        self.assertEqual(self.status("close", hms(21, 30))[1], "Opens tomorrow at 6:50 AM (in 9h 20m)")

    def test_door_that_should_be_otherwise_says_so(self):
        self.assertEqual(self.status("close", hms(12))[1], "Will open at the next check")     # failsafe daytime
        self.assertEqual(self.status("open", hms(23))[1], "Will close at the next check")     # failsafe night

    def test_moving_door_shows_the_next_move_not_due_now(self):
        text, nxt, cls = self.status("opening", hms(7))
        self.assertEqual((text, cls), ("Opening", "s-amber"))
        self.assertTrue(nxt.startswith("Closes at"), nxt)

    def test_blocked_and_unknown_are_flagged(self):
        self.assertEqual(self.status("openblocked", hms(12))[0], "Blocked while opening")
        self.assertEqual(self.status("closeblocked", hms(12))[2], "s-red")
        text, _, cls = self.status("stopped", hms(12))
        self.assertEqual((text, cls), ("Unknown", "s-red"))

    def test_open_door_left_open_at_night_without_failsafe_closes_tomorrow(self):
        # failsafe off: nothing closes it outside the 10-minute window, so the honest answer is tomorrow
        text, nxt, cls = self.status("open", hms(23), failsafe=False)
        self.assertEqual(text, "Open")
        self.assertTrue(nxt.startswith("Closes tomorrow at"), nxt)

    def test_no_schedule_without_sun_data_and_failsafe(self):
        self.assertEqual(self.status("close", hms(12), today=None, tomorrow=None, failsafe=False)[1],
                         "No schedule: no sun data and failsafe is off")

    def test_failsafe_times_are_used_when_given_in_place_of_sun_data(self):
        text, nxt, _ = st.door_status("close", hms(3), (C2O, O2C), (C2O, O2C), True, C2O, O2C, padding)
        self.assertEqual(nxt, "Opens at 6:50 AM (in 3h 50m)")
        text, nxt, _ = st.door_status("open", hms(12), (C2O, O2C), (C2O, O2C), True, C2O, O2C, padding)
        self.assertEqual(nxt, "Closes at 10:40 PM (in 10h 40m)")

    def test_next_event_agrees_with_what_auto_check_does(self):
        # for many days: the time we announce is the second the real rule starts acting, and not before
        for failsafe in (False, True):
            for rise in range(hms(4), hms(9), 1800):
                for sett in range(hms(15), hms(22), 1800):
                    day = (rise, sett)
                    pad = padding(sett)
                    for now in range(0, 86400, 5400):
                        nxt = st.door_next(now, day, day, failsafe, C2O, O2C, padding)
                        kind, at, offset = nxt
                        if offset == 1:
                            self.assertTrue(at + 86400 > now)
                            continue
                        self.assertTrue(at > now)
                        got = auto_check(at, rise, sett + pad, failsafe, C2O, O2C)
                        self.assertTrue(got is not None and got[0] == kind, (failsafe, day, now, nxt, got))
                        if not failsafe:
                            self.assertTrue(auto_check(at - 1, rise, sett + pad, failsafe, C2O, O2C) is None,
                                            (day, now, nxt))

    def test_kind_filters_the_answer(self):
        args = (hms(12), DEC_TODAY, DEC_TOMORROW, True, C2O, O2C, padding)
        self.assertEqual(st.door_next(*args)[0], "close")
        self.assertEqual(st.door_next(*args, kind="close")[0], "close")
        self.assertEqual(st.door_next(*args, kind="open")[2], 1)       # the next open is tomorrow
        self.assertTrue(st.door_next(hms(12), None, None, True, C2O, O2C, padding) is None)


class LightTests(unittest.TestCase):
    def test_windows_match_the_original_inline_rule(self):
        # status.light_windows replaced the formula inside main.auto_light_check: same decisions everywhere
        checked = 0
        for sunrise in range(hms(4), hms(8), 1800):
            for sunset in range(hms(16), hms(21), 1800):
                for desired in (36000, 50400, 60000):
                    for pad in (0, 1800, 7000.5):
                        windows = st.light_windows(sunrise, sunset, desired, pad)
                        for now in range(0, 86400, 600):
                            new = windows is not None and any(a <= now < b for a, b in windows)
                            self.assertEqual(new, old_light_is_on(now, sunrise, sunset, desired, pad),
                                             (sunrise, sunset, desired, pad, now))
                            checked += 1
        self.assertTrue(checked > 100000)

    def test_long_days_need_no_light(self):
        self.assertTrue(st.light_windows(*SUMMER, 50400, 0) is None)

    def test_december_windows(self):
        (a, b), (c, d) = st.light_windows(DEC_TODAY[0], DEC_TODAY[1], 50400, padding(DEC_TODAY[1]))
        self.assertEqual((st.short_clock(a), st.short_clock(b)), ("4:46 AM", "7:08 AM"))
        self.assertEqual((st.short_clock(c), st.short_clock(d)), ("4:24 PM", "8:45 PM"))

    def windows(self):
        return st.light_windows(DEC_TODAY[0], DEC_TODAY[1], 50400, padding(DEC_TODAY[1]))

    def test_next_when_off(self):
        w, tw = self.windows(), self.windows()
        self.assertEqual(st.light_next(hms(2), False, w, tw), ("on", w[0][0], 0))
        self.assertEqual(st.light_next(hms(12), False, w, tw), ("on", w[1][0], 0))
        self.assertEqual(st.light_next(hms(22), False, w, tw), ("on", tw[0][0], 1))
        self.assertTrue(st.light_next(hms(22), False, w, None) is None)

    def test_next_when_on(self):
        w = self.windows()
        self.assertEqual(st.light_next(hms(5), True, w, w), ("off", w[0][1], 0))
        self.assertEqual(st.light_next(hms(18), True, w, w), ("off", w[1][1], 0))

    def test_light_on_or_off_against_its_window_is_done_at_the_next_check(self):
        w = self.windows()
        self.assertEqual(st.light_next(hms(12), True, w, w), ("off", hms(12), 0))    # on by hand at noon
        self.assertEqual(st.light_next(hms(5), False, w, w), ("on", hms(5), 0))      # off inside a window
        self.assertEqual(st.light_next(hms(12), True, None, None), ("off", hms(12), 0))

    def test_window_edges_are_clamped_to_the_day(self):
        # a start before midnight and an end after it, as in the real rule near the poles or with a big target
        w = ((-1800, 1200), (hms(23), hms(25)))
        self.assertEqual(st.light_next(hms(22), False, w, w), ("on", hms(23), 0))
        self.assertEqual(st.light_next(hms(23, 30), True, w, w), ("off", 86400, 0))
        self.assertEqual(st.light_next(hms(22), False, ((-1800, 1200), (hms(23), hms(25))), (((-1800, 1200), (0, 0)))),
                         ("on", hms(23), 0))
        self.assertEqual(st.light_next(hms(12), False, None, w), ("on", 0, 1))       # tomorrow's start clamps to 00:00

    def status(self, is_on, now, today=DEC_TODAY, tomorrow=DEC_TOMORROW, desired=50400):
        return st.light_status(is_on, now, today, tomorrow, desired, padding)

    def test_status_texts(self):
        self.assertEqual(self.status(False, hms(2)), ("OFF", "Turns on at 4:46 AM (in 2h 46m)", ""))
        self.assertEqual(self.status(True, hms(5)), ("ON", "Turns off at 7:08 AM (in 2h 8m)", "s-amber"))
        self.assertEqual(self.status(False, hms(22))[1].split(" at ")[0], "Turns on tomorrow")
        self.assertEqual(self.status(False, hms(17))[1], "Turns on at the next check")
        self.assertEqual(self.status(True, hms(12))[1], "Turns off at the next check")

    def test_status_when_days_are_long_or_data_is_missing(self):
        self.assertEqual(self.status(False, hms(12), SUMMER, SUMMER)[1],
                         "Not needed today or tomorrow: the days are long enough")
        self.assertEqual(self.status(False, hms(12), None, None)[1], "No sun data: the light stays off")
        # long today but short tomorrow: tomorrow's first window is the next event
        self.assertEqual(self.status(False, hms(12), SUMMER, DEC_TOMORROW)[1].split(" at ")[0], "Turns on tomorrow")


class HeatTests(unittest.TestCase):
    def test_off_shows_the_temperature_that_turns_it_on(self):
        self.assertEqual(st.heat_status(33.3, 4, False, 20, True),
                         ("33.3°F", "Heat OFF", "turns on below 20°F", "read 4s ago", ""))

    def test_on_shows_the_temperature_that_turns_it_off(self):
        self.assertEqual(st.heat_status(18.0, 4, True, 20, True),
                         ("18.0°F", "Heat ON", "turns off above 25°F", "read 4s ago", "s-orange"))

    def test_decimal_threshold(self):
        self.assertEqual(st.heat_status(30, 4, False, 34.5, True)[2], "turns on below 34.5°F")
        self.assertEqual(st.heat_status(30, 4, True, 34.5, True)[2], "turns off above 39.5°F")

    def test_age_in_minutes_and_missing_values(self):
        self.assertEqual(st.heat_status(30, 59, False, 20, True)[3], "read 59s ago")
        self.assertEqual(st.heat_status(30, 150, False, 20, True)[3], "read 2m ago")
        self.assertEqual(st.heat_status(30, None, False, 20, True)[3], "")

    def test_no_reading_yet_and_no_sensor(self):
        text, state, nxt, age, cls = st.heat_status(None, None, False, 20, True)
        self.assertEqual((text, state, nxt, age), ("No reading", "Heat OFF", "turns on below 20°F", ""))
        text, state, nxt, age, cls = st.heat_status(None, None, True, 20, False)
        self.assertEqual((text, state, cls), ("No sensor", "Heat ON", "s-orange"))
        self.assertTrue("by hand" in nxt)

    def test_thresholds_match_main_auto_temp_check(self):
        # main: on when temp < T (and off), off when T + 5 < temp (and on)
        T = 20
        for temp in (10, 19.9, 20, 20.1, 24.9, 25, 25.1, 40):
            on_next = st.heat_status(temp, 1, False, T, True)[2]
            off_next = st.heat_status(temp, 1, True, T, True)[2]
            self.assertEqual(on_next, "turns on below 20°F")
            self.assertEqual(off_next, "turns off above 25°F")


class StyleTests(unittest.TestCase):
    def test_every_colour_class_is_defined_exactly_once_in_the_css(self):
        # one of these once clashed with the log box's `.l` style and made a card render in monospace
        import web_ui
        used = set()
        for door_state in ("open", "close", "opening", "closing", "stopped", "openblocked", "closeblocked"):
            used.add(st.door_status(door_state, hms(12), DEC_TODAY, DEC_TOMORROW, True, C2O, O2C, padding)[2])
        for on in (False, True):
            used.add(st.light_status(on, hms(12), DEC_TODAY, DEC_TOMORROW, 50400, padding)[2])
            used.add(st.heat_status(30.0, 1, on, 20, True)[4])
            used.add(st.heat_status(None, None, on, 20, False)[4])
        used.discard("")
        self.assertEqual(used, {"s-green", "s-amber", "s-orange", "s-red"})
        for cls in used:
            self.assertEqual(web_ui.PAGE_HEAD.count("." + cls + "{"), 1, cls)


class BuildTests(unittest.TestCase):
    def build(self, now, **over):
        a = dict(now_sec=now, door_state="close", light_on=False, heat_on=False, temp_f=33.3, temp_age_s=4,
                 has_temp_sensor=True, today=DEC_TODAY, tomorrow=DEC_TOMORROW, door_fallback=(C2O, O2C),
                 failsafe=True, max_closed_to_open=C2O, max_open_to_closed=O2C, desired_daylight=50400,
                 toggle_temp=20, padding_fn=padding)
        a.update(over)
        return st.build(**a)

    KEYS = ["s_door", "s_door_next", "s_door_cls", "s_light", "s_light_next", "s_light_cls",
            "s_heat_temp", "s_heat", "s_heat_next", "s_heat_age", "s_heat_cls"]

    def test_all_keys_present(self):
        cards = self.build(hms(3))
        self.assertEqual(sorted(cards.keys()), sorted(self.KEYS))

    def test_no_sun_data_uses_the_failsafe_schedule_for_the_door(self):
        cards = self.build(hms(3), today=None, tomorrow=None)
        self.assertEqual(cards["s_door_next"], "Opens at 6:50 AM (in 3h 50m)")
        self.assertEqual(cards["s_light_next"], "No sun data: the light stays off")

    def test_no_sun_data_and_no_failsafe(self):
        cards = self.build(hms(3), today=None, tomorrow=None, failsafe=False, door_fallback=None)
        self.assertEqual(cards["s_door_next"], "No schedule: no sun data and failsafe is off")

    def test_every_day_of_a_real_year_at_every_hour(self):
        # real sun times for 2026: no crash, sensible words, a future time for every announced event
        try:
            with open("../dev/fixtures/sun_nyc_2026.json") as f:
                days = json.load(f)["days"]
        except OSError:
            return                                       # the fixtures are not on the board
        keys = sorted(days)
        for i in range(0, len(keys) - 1, 3):
            today = (parse_time(days[keys[i]]["sunrise"]), parse_time(days[keys[i]]["sunset"]))
            tomorrow = (parse_time(days[keys[i + 1]]["sunrise"]), parse_time(days[keys[i + 1]]["sunset"]))
            for now in range(0, 86400, 3 * HOUR + 421):
                for door_state in ("open", "close"):
                    for light_on in (False, True):
                        c = self.build(now, door_state=door_state, light_on=light_on, today=today, tomorrow=tomorrow)
                        self.assertTrue(c["s_door"] in ("Open", "Closed"))
                        self.assertTrue(c["s_door_next"].startswith(("Opens ", "Closes ", "Will ")), c["s_door_next"])
                        self.assertTrue(c["s_light_next"].startswith(("Turns ", "Not needed")), c["s_light_next"])
                        self.assertTrue("in -" not in c["s_door_next"] + c["s_light_next"])


if __name__ == "__main__":
    unittest.main()
