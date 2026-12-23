"""Run on a PC: python3 web_ui_test.py  or  micropython web_ui_test.py
(web_ui has no hardware imports; MicroPython needs `micropython -m mip install unittest` once)"""
import json
import unittest
import web_ui


class FakeHandlers:
    favicon = b"ICO"

    def __init__(self):
        self.calls = []

    def page(self):
        return "PAGE"

    def status(self):
        return {"door": "open", "current_mv": 5}

    def action(self, name):
        self.calls.append(("action", name))

    def update_settings(self, settings):
        self.calls.append(("settings", settings))


class FormatTests(unittest.TestCase):
    def test_fmt_ms(self):
        self.assertEqual(web_ui.fmt_ms(1782.4), "29m 42s")
        self.assertEqual(web_ui.fmt_ms(0), "0m 00s")
        self.assertEqual(web_ui.fmt_ms(65), "1m 05s")

    def test_fmt_clock(self):
        self.assertEqual(web_ui.fmt_clock(17 * 3600 + 14 * 60 + 42), "5:14:42 PM")
        self.assertEqual(web_ui.fmt_clock(0), "12:00:00 AM")
        self.assertEqual(web_ui.fmt_clock(12 * 3600), "12:00:00 PM")
        self.assertEqual(web_ui.fmt_clock(86400 + 3600 + 5), "1:00:05 AM")

    def test_sunset_rows_rendered(self):
        names = set(part.split("}")[0] for part in web_ui.PAGE.split("{")[1:])
        state = {n: "x" for n in names}
        state.update(failsafe=False, heat_status="OFF", light_status="OFF", sunset_str="4:35:00 PM", padding_seconds=1782.4, close_seconds=16 * 3600 + 35 * 60 + 1782 + 600)
        html = web_ui.render_page(state)
        self.assertIn("+29m 42s", html)  # padding_str carries its own +
        self.assertIn("5:14:42 PM", html)  # 4:35:00 + 29:42 + 10:00


class ParseTests(unittest.TestCase):
    def test_each_action_is_found(self):
        for name in web_ui.ACTIONS:
            self.assertEqual(web_ui.parse_action(f"GET /?action={name} HTTP/1.1"), name)

    def test_no_action(self):
        self.assertIsNone(web_ui.parse_action("GET /? HTTP/1.1"))

    def test_settings_require_update_button(self):
        self.assertEqual(web_ui.parse_settings("GET /?current_threshold=5&action=open HTTP/1.1"), {})

    def test_settings_parsed(self):
        req = ("GET /?current_threshold=1200&move_timeout_open_ms=9000&move_timeout_close_ms=8000"
               "&sun_seconds=50400&heat_toggle_temp=35&Update+Settings=1 HTTP/1.1")
        self.assertEqual(web_ui.parse_settings(req), {
            "current_threshold": 1200, "move_timeout_open_ms": 9000,
            "move_timeout_close_ms": 8000, "sun_seconds": 50400, "heat_toggle_temp": 35})

    def test_bad_or_empty_setting_skipped(self):
        req = "GET /?current_threshold=&heat_toggle_temp=abc&sun_seconds=7&Update+Settings=1 HTTP/1.1"
        self.assertEqual(web_ui.parse_settings(req), {"sun_seconds": 7})


class HandleRequestTests(unittest.TestCase):
    def test_action_redirects_and_calls_handler(self):
        h = FakeHandlers()
        self.assertEqual(web_ui.handle_request("GET /?action=open HTTP/1.1", h), [web_ui.REDIRECT])
        self.assertEqual(h.calls, [("action", "open")])

    def test_settings_redirect(self):
        h = FakeHandlers()
        web_ui.handle_request("GET /?sun_seconds=9&Update+Settings=1 HTTP/1.1", h)
        self.assertEqual(h.calls, [("settings", {"sun_seconds": 9})])

    def test_bare_query_redirects_without_calls(self):
        h = FakeHandlers()
        self.assertEqual(web_ui.handle_request("GET /? HTTP/1.1", h), [web_ui.REDIRECT])
        self.assertEqual(h.calls, [])

    def test_ping(self):
        chunks = web_ui.handle_request("GET /ping HTTP/1.1", FakeHandlers())
        self.assertTrue(chunks[0].endswith("pong"))

    def test_status_json(self):
        chunks = web_ui.handle_request("GET /status HTTP/1.1", FakeHandlers())
        self.assertIn("application/json", chunks[0])
        # key order differs between CPython and MicroPython, so compare parsed JSON
        self.assertEqual(json.loads(chunks[1]), {"door": "open", "current_mv": 5})

    def test_favicon(self):
        chunks = web_ui.handle_request("GET /favicon.ico HTTP/1.1", FakeHandlers())
        self.assertIn(b"image/x-icon", chunks[0])
        self.assertEqual(chunks[1], b"ICO")

    def test_anything_else_serves_page(self):
        self.assertEqual(web_ui.handle_request("GET / HTTP/1.1", FakeHandlers()), [web_ui.PAGE_HEAD, "PAGE"])

    def test_head_is_not_formatted(self):
        # CSS braces must stay single; PAGE_HEAD is sent as-is
        self.assertIn("body{margin:0", web_ui.PAGE_HEAD)
        self.assertTrue(web_ui.PAGE_HEAD.startswith("<!DOCTYPE html>"))

    def test_form_fields_match_parsers(self):
        for key in web_ui.SETTING_KEYS:
            self.assertIn(f'name="{key}"', web_ui.PAGE)
        for name in web_ui.ACTIONS:
            if name in ("toggle_door", "toggle_light", "toggle_heat"):
                continue  # no button of their own: a click on the card sends them
            self.assertIn(f'name="action" value="{name}"', web_ui.PAGE)
        # clicking a status card (not one of its buttons) runs the same toggle
        for name in ("toggle_door", "toggle_light", "toggle_heat"):
            self.assertIn(f"location='/?action={name}'", web_ui.PAGE)
        self.assertEqual(web_ui.parse_action("GET /?action=toggle_door HTTP/1.1"), "toggle_door")
        self.assertIn('name="Update Settings"', web_ui.PAGE)


class RenderTests(unittest.TestCase):
    def test_state_covers_every_placeholder(self):
        # no `re.findall` on MicroPython, so pull names out by hand
        names = set(part.split("}")[0] for part in web_ui.PAGE.split("{")[1:])
        state = {n: n.upper() for n in names}
        state.update(failsafe=False, heat_status="OFF", light_status="OFF", padding_seconds=60, close_seconds=0)  # derived fields are built by render_page
        html = web_ui.render_page(state)
        for n in names - {"padding_str", "close_time_str", "failsafe_cls", "failsafe_label", "heat_hint", "light_hint"}:
            self.assertIn(n.upper(), html)

    def test_floats_rounded_and_none_kept(self):
        names = set(part.split("}")[0] for part in web_ui.PAGE.split("{")[1:])
        state = {n: "x" for n in names}
        state.update(failsafe=False, heat_status="OFF", light_status="OFF", internal_temperature=98.59999999999999, ds_temperature=None, free_memory=101.46484375,
                     padding_seconds=60, close_seconds=0)
        html = web_ui.render_page(state)
        self.assertIn("98.6F", html)
        self.assertIn("101.5KB", html)
        self.assertIn("None", html)  # missing sensor still shown, as before

    def _state(self, **over):
        names = set(part.split("}")[0] for part in web_ui.PAGE.split("{")[1:])
        state = {n: "x" for n in names}
        state.update(failsafe=False, heat_status="OFF", light_status="OFF", padding_seconds=60, close_seconds=0)
        state.update(over)
        return state

    def test_no_sun_data_shows_na(self):
        html = web_ui.render_page(self._state(sunset_str="N/A", padding_seconds=None, close_seconds=None))
        self.assertIn("<dt>Sunset supplement<small>Extra time added after sunset</small></dt><dd>N/A</dd>", html)
        self.assertIn("</small></dt><dd>N/A</dd>\n<dt>Failsafe open by", html)

    def test_toggle_classes_follow_state(self):
        on = web_ui.render_page(self._state(failsafe=True, heat_status="ON", light_status="ON"))
        off = web_ui.render_page(self._state(failsafe=False, heat_status="OFF", light_status="OFF"))
        self.assertIn('<button class="on" name="action" value="failsafe"', on)
        self.assertIn('<button class="off" name="action" value="failsafe"', off)

    def test_each_card_holds_its_own_buttons(self):
        html = web_ui.render_page(self._state(failsafe=True, heat_status="ON", light_status="OFF"))
        door, light, heat, system, settings = (html.index("<h2>Door</h2>"), html.index("<h2>Light</h2>"),
                                               html.index("<h2>Heat</h2>"), html.index("<h2>System</h2>"),
                                               html.index("<h2>Settings</h2>"))
        parts = {
            "door": html[door:light], "light": html[light:heat], "heat": html[heat:system], "system": html[system:settings],
        }
        for value in ("open", "close", "stop", "failsafe"):
            self.assertIn(f'value="{value}"', parts["door"])
        # light and heat have no button: the whole card is the toggle
        self.assertTrue("<button" not in parts["light"] and "<button" not in parts["heat"])
        self.assertIn('value="sync"', parts["system"])
        self.assertIn('value="reset"', parts["system"])
        self.assertTrue("Toggle" not in html and "from ON" not in html)
        self.assertIn("Failsafe ON: switch off", parts["door"])
        self.assertIn("Click to switch on", parts["light"])
        self.assertIn("Click to switch off", parts["heat"])

    def test_settings_form_is_last_and_separate(self):
        html = web_ui.render_page(self._state())
        self.assertEqual(html.count("<form"), 2)
        self.assertTrue(html.index("<h2>Device</h2>") < html.index("<h2>Settings</h2>"))
        # the settings inputs and Update button live in the second form
        second = html[html.rindex("<form"):]
        self.assertIn('name="Update Settings"', second)
        self.assertIn('name="current_threshold"', second)
        self.assertTrue('name="action"' not in second)

    def test_the_light_setting_is_labelled_in_seconds_not_milliseconds(self):
        label = web_ui.PAGE[web_ui.PAGE.index('name="sun_seconds"') - 120:web_ui.PAGE.index('name="sun_seconds"')]
        self.assertTrue("Minimum light per day (seconds)" in label, label)
        self.assertTrue("(ms)" not in label, label)

    def test_status_cards_come_first(self):
        names = set(part.split("}")[0] for part in web_ui.PAGE.split("{")[1:])
        state = {n: "x" for n in names}
        state.update(failsafe=False, heat_status="OFF", light_status="OFF", padding_seconds=60, close_seconds=0, s_door="Open", s_door_next="Closes at 6:42 PM (in 1h 14m)",
                     s_light="OFF", s_light_next="Turns on at 4:24 PM (in 3h 10m)", s_heat_temp="33.3°F",
                     s_heat="Heat OFF", s_heat_next="turns on below 20°F", s_heat_age="read 4s ago")
        html = web_ui.render_page(state)
        door, light, heat, controls = (html.index("<h2>Door</h2>"), html.index("<h2>Light</h2>"),
                                       html.index("<h2>Heat</h2>"), html.index("<h2>System</h2>"))
        self.assertTrue(door < light < heat < controls)
        for text in ("Closes at 6:42 PM (in 1h 14m)", "Turns on at 4:24 PM (in 3h 10m)", "33.3°F",
                     "turns on below 20°F", "read 4s ago"):
            self.assertTrue(text in html, text)

    def test_missing_state_key_fails(self):
        with self.assertRaises(KeyError):
            web_ui.render_page({})


if __name__ == "__main__":
    unittest.main()
