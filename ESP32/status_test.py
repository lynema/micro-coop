"""Run on a PC from the ESP32 folder:  python3 status_test.py   or   micropython status_test.py

Checks the door/light/heat status cards. The most important tests compare the status code with the
code that really drives the hardware (door.auto_check for the door; for the light, the minimum-light
and door-open rules in status.day_spans / light_decision, which main.auto_light_check uses), over a
full year of real sun times.
"""
import json
import unittest
import status as st
from door import auto_check, open_start_sec, close_start_sec
from time_utils import parse_time

C2O, O2C = 7 * 3600, 22 * 3600 + 30 * 60          # the failsafe times in main.py
HOUR = 3600


def padding(sunset):                                 # main.get_sunset_padding_time
    return (O2C - sunset) * .33 if sunset < O2C else 0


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


def year_of_days(step=3):
    """(sunrise, sunset) for days of 2026 from the real-data fixture, or [] when it is not there."""
    try:
        with open("../dev/fixtures/sun_nyc_2026.json") as f:
            days = json.load(f)["days"]
    except OSError:
        return []                                       # the fixtures are not on the board
    keys = sorted(days)
    return [(parse_time(days[k]["sunrise"]), parse_time(days[k]["sunset"])) for k in keys[::step]]


def spans_for(day, desired=50400, failsafe=True):
    return st.day_spans(day, desired, failsafe, C2O, O2C, padding)


class LightWindowTests(unittest.TestCase):
    """The minimum-light rule: natural daylight plus the lamp is at least `desired`, split evenly."""

    def test_the_minimum_is_met_every_day_of_a_real_year(self):
        for desired in (36000, 37800, 50400):
            for sunrise, sunset in year_of_days(1):
                w = st.light_windows(sunrise, sunset, desired)
                if w is None:
                    self.assertTrue(sunset - sunrise >= desired)
                    continue
                total = w[1][1] - w[0][0]               # first lamp second to last lamp second, daylight included
                self.assertTrue(desired <= total <= desired + 1, (sunrise, sunset, desired, total))

    def test_the_lamp_is_split_evenly_before_sunrise_and_after_sunset(self):
        for desired in (36000, 37800, 50400):
            for sunrise, sunset in year_of_days(1):
                w = st.light_windows(sunrise, sunset, desired)
                if w is not None:
                    before, after = sunrise - w[0][0], w[1][1] - sunset
                    self.assertTrue(abs(before - after) <= 1, (before, after))

    def test_long_days_need_no_lamp_for_the_minimum(self):
        self.assertTrue(st.light_windows(*SUMMER, 50400) is None)
        self.assertTrue(st.light_windows(hms(7), hms(17, 30), hms(10, 30)) is None)    # exactly 10:30 of daylight

    def test_a_december_day(self):
        (a, b), (c, d) = st.light_windows(DEC_TODAY[0], DEC_TODAY[1], 37800)
        self.assertEqual((st.short_clock(a), st.short_clock(b)), ("6:31 AM", "7:08 AM"))
        self.assertEqual((st.short_clock(c), st.short_clock(d)), ("4:24 PM", "5:01 PM"))
        self.assertTrue(37800 <= d - a <= 37801)        # 10:30 of light from 6:31 to 5:01 (the extension rounds up)


class DaySpansTests(unittest.TestCase):
    """The minimum-light windows plus the dark time while the door is open."""

    def test_spans_are_sorted_and_never_overlap(self):
        for failsafe in (False, True):
            for day in year_of_days(1):
                spans = spans_for(day, 37800, failsafe)
                for (a, b), (c, d) in zip(spans, spans[1:]):
                    self.assertTrue(a < b < c < d)

    def test_the_light_is_wanted_whenever_the_door_is_scheduled_open_in_the_dark(self):
        for failsafe in (False, True):
            for day in year_of_days(2):
                sunrise, sunset = day
                spans = spans_for(day, 37800, failsafe)
                opens = open_start_sec(sunrise, failsafe, C2O)
                closes = close_start_sec(sunset + padding(sunset), failsafe, O2C)
                for now in range(0, 86400, 120):
                    dark = now < sunrise or now >= sunset
                    if opens <= now < closes and dark:
                        self.assertTrue(any(a <= now < b for a, b in spans), (failsafe, day, now))

    def test_a_december_day_runs_from_before_the_door_opens_to_after_it_closes(self):
        spans = spans_for(DEC_TODAY, 37800, True)
        self.assertEqual([(st.short_clock(a), st.short_clock(b)) for a, b in spans],
                         [("6:31 AM", "7:08 AM"), ("4:24 PM", "6:38 PM")])   # 6:38 PM: the door closes

    def test_a_summer_day_has_only_the_dark_door_time(self):
        spans = spans_for(SUMMER, 37800, True)
        self.assertEqual([(st.short_clock(a), st.short_clock(b)) for a, b in spans],
                         [("5:15 AM", "5:25 AM"), ("8:31 PM", "9:20 PM")])

    def test_without_failsafe_the_door_follows_the_sun_only(self):
        spans = spans_for(DEC_TODAY, 37800, False)
        self.assertEqual(st.short_clock(spans[0][0]), "6:31 AM")    # the minimum-light window starts first
        self.assertTrue(spans[0][1] > DEC_TODAY[0])


class LightDecisionTests(unittest.TestCase):
    """status.light_decision is what main.auto_light_check does."""

    def test_the_light_is_on_exactly_when_scheduled_or_the_door_is_open_in_the_dark(self):
        checked = 0
        for day in year_of_days(9):
            spans = spans_for(day, 37800, True)
            for now in range(0, 86400, 900):
                scheduled = any(a <= now < b for a, b in spans)
                for door_open_dark in (False, True):
                    want = scheduled or door_open_dark
                    for is_on in (False, True):
                        action, message = st.light_decision(now, is_on, spans, False, door_open_dark)
                        expected = "on" if (want and not is_on) else ("off" if (is_on and not want) else None)
                        self.assertEqual(action, expected, (day, now, door_open_dark, is_on))
                        self.assertEqual(message is None, action is None)
                        checked += 1
        self.assertTrue(checked > 10000)

    def test_the_door_open_in_the_dark_turns_the_light_on_even_with_nothing_scheduled(self):
        self.assertEqual(st.light_decision(hms(23), False, [], False, True),
                         ("on", "Light on: the door is open and it is dark"))
        self.assertEqual(st.light_decision(hms(23), True, [], True, True), (None, None))

    def test_closing_the_door_ends_it(self):
        self.assertEqual(st.light_decision(hms(23), True, [], True, False),
                         ("off", "Light off: its scheduled time is over"))

    def test_off_by_hand_outside_the_schedule_says_so(self):
        self.assertEqual(st.light_decision(hms(12), True, spans_for(DEC_TODAY), False, False),
                         ("off", "Light off: it was switched on by hand outside its scheduled times"))

    def test_scheduled_messages_name_the_part_of_the_day_and_the_end(self):
        spans = spans_for(DEC_TODAY, 37800, True)
        self.assertEqual(st.light_decision(hms(6, 40), False, spans, False, False),
                         ("on", "Light on: morning light until 7:08 AM"))
        self.assertEqual(st.light_decision(hms(17), False, spans, False, False),
                         ("on", "Light on: evening light until 6:38 PM"))

    def test_messages_never_show_fractions_of_a_second(self):
        for pad_day in (DEC_TODAY, DEC_TOMORROW, SUMMER):
            spans = spans_for(pad_day, 37800, True)
            for now in range(0, 86400, 600):
                message = st.light_decision(now, False, spans, False, False)[1]
                self.assertTrue(message is None or ("." not in message and "seconds" not in message), message)

    def test_an_end_after_midnight_is_shown_as_midnight(self):
        self.assertEqual(st.light_decision(hms(21), False, [(hms(20), hms(26))], False, False)[1],
                         "Light on: evening light until 12:00 AM")


class LightStatusTests(unittest.TestCase):
    def status(self, is_on, now, door="close", today=DEC_TODAY, tomorrow=DEC_TOMORROW, desired=37800, failsafe=True):
        return st.light_status(is_on, now, today, tomorrow, desired, door, failsafe, C2O, O2C, padding)

    def test_it_says_when_the_light_comes_on_and_goes_off(self):
        self.assertEqual(self.status(False, hms(3)), ("OFF", "Turns on at 6:31 AM (in 3h 31m)", ""))
        self.assertEqual(self.status(True, hms(18), "open"), ("ON", "Turns off at 6:38 PM (in 38m)", "s-amber"))

    def test_after_the_door_has_closed_the_next_start_is_tomorrow(self):
        text, nxt, cls = self.status(False, hms(21), "close")
        self.assertEqual(nxt.split(" at ")[0], "Turns on tomorrow")

    def test_due_now_wording(self):
        self.assertEqual(self.status(False, hms(17), "open")[1], "Turns on at the next check")
        self.assertEqual(self.status(True, hms(12), "close")[1], "Turns off at the next check")

    def test_the_light_follows_the_door_outside_the_planned_times(self):
        # failsafe off and the door left open at 11 PM: nothing is scheduled but the light must be on
        self.assertEqual(self.status(False, hms(23), "open", failsafe=False)[1], "Turns on at the next check, the door is open")
        self.assertEqual(self.status(True, hms(23), "open", failsafe=False)[1], "Stays on while the door is open")

    def test_daylight_with_the_door_open_does_not_need_the_light(self):
        self.assertTrue("Turns on at" in self.status(False, hms(12), "open")[1])
        self.assertEqual(self.status(False, hms(12), "open")[0], "OFF")

    def test_a_long_day_still_lights_the_dark_door_time(self):
        text, nxt, cls = self.status(False, hms(12), "open", today=SUMMER, tomorrow=SUMMER)
        self.assertEqual(nxt.split(" (")[0], "Turns on at 8:31 PM")

    def test_without_sun_data(self):
        self.assertEqual(self.status(False, hms(12), today=None, tomorrow=None)[1], "No sun data: the light stays off")

    def test_the_announced_time_is_when_the_decision_really_flips(self):
        for day in year_of_days(11):
            spans = spans_for(day, 37800, True)
            for now in range(0, 86400, 7200):
                nxt = st.light_next(now, False, spans, spans)
                if nxt is None or nxt[2] != 0 or nxt[1] <= now:
                    continue
                self.assertEqual(st.light_decision(nxt[1], False, spans, False, False)[0], "on")
                self.assertEqual(st.light_decision(nxt[1] - 1, False, spans, False, False)[0], None)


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
            used.add(st.light_status(on, hms(12), DEC_TODAY, DEC_TOMORROW, 50400, "close", True, C2O, O2C, padding)[2])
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
                        self.assertTrue(c["s_light_next"].startswith(("Turns ", "Stays on", "Not needed")), c["s_light_next"])
                        self.assertTrue("in -" not in c["s_door_next"] + c["s_light_next"])


if __name__ == "__main__":
    unittest.main()
