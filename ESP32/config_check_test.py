"""Run on a PC: python3 config_check_test.py  or  micropython config_check_test.py"""
import json
import unittest
import config_check as cc

GOOD_PINS = {
    "temp": {"data": 4}, "i2c": {"sda": 21, "sdc": 22}, "relay": {"light": 9, "heat": 18},
    "ibt": {"in2": 3, "l_en": 10, "r_en": 11, "in1": 2}, "pixel": {"din": 8},
}


def good_motor():
    return {"move_timeout_close_ms": 55000, "move_timeout_open_ms": 55000, "sun_seconds": 36000,
            "heat_toggle_temp": 20, "current_threshold": 550, "pin": json.loads(json.dumps(GOOD_PINS))}


def good_config():
    return {"latitude": 40.74, "longitude": -73.98, "ssid": "coop", "password": "secret"}


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


class ConfigTests(unittest.TestCase):
    def test_good_config_has_no_warnings(self):
        cfg = good_config()
        self.assertEqual(cc.check_config(cfg), [])
        expected = good_config()
        expected["elevation"] = 0  # optional settings, filled in with their defaults
        expected["sun_download"] = True
        self.assertEqual(cfg, expected)

    def test_bad_values_become_offline_defaults(self):
        cfg = {"latitude": 123, "longitude": "x", "ssid": "", "password": 5}
        warnings = cc.check_config(cfg)
        self.assertEqual(len(warnings), 4)
        self.assertEqual(cfg, {"latitude": None, "longitude": None, "ssid": "", "password": "", "elevation": 0,
                               "sun_download": True})

    def test_missing_keys_warn(self):
        cfg = {}
        self.assertEqual(len(cc.check_config(cfg)), 4)
        self.assertEqual(cfg["ssid"], "")

    def test_empty_password_is_allowed(self):
        cfg = good_config()
        cfg["password"] = ""
        self.assertEqual(cc.check_config(cfg), [])

    def test_quoted_coordinates_still_work(self):
        # the old code only used them in a URL, so "40.74" in the file worked; keep it working
        cfg = good_config()
        cfg["latitude"], cfg["longitude"] = "40.741895", " -73.989308 "
        self.assertEqual(cc.check_config(cfg), [])
        self.assertEqual((cfg["latitude"], cfg["longitude"]), ("40.741895", " -73.989308 "))

    def test_out_of_range_or_non_numeric_text_rejected(self):
        for bad in ("north", "", "91", "nan", "1e999"):
            cfg = good_config()
            cfg["latitude"] = bad
            self.assertEqual(len(cc.check_config(cfg)), 1)
            self.assertEqual(cfg["latitude"], None)

    def test_ssid_length_is_in_bytes(self):
        cfg = good_config()
        cfg["ssid"] = "é" * 17          # 34 bytes
        self.assertEqual(len(cc.check_config(cfg)), 1)

    def test_sun_download_is_on_by_default_and_can_be_switched_off(self):
        cfg = good_config()
        self.assertEqual(cc.check_config(cfg), [])
        self.assertEqual(cfg["sun_download"], True)        # on unless config.json says false
        cfg["sun_download"] = False
        self.assertEqual(cc.check_config(cfg), [])
        self.assertEqual(cfg["sun_download"], False)
        for bad in ("yes", 1, 0, None, "false"):
            cfg["sun_download"] = bad
            warnings = cc.check_config(cfg)
            self.assertEqual(len(warnings), 1)
            self.assertTrue("sun_download" in warnings[0])
            self.assertEqual(cfg["sun_download"], True)    # not a real true/false: the default applies

    def test_elevation_is_optional_and_checked(self):
        cfg = good_config()
        self.assertEqual(cc.check_config(cfg), [])
        self.assertEqual(cfg["elevation"], 0)
        cfg["elevation"] = 42
        self.assertEqual(cc.check_config(cfg), [])
        self.assertEqual(cfg["elevation"], 42)
        cfg["elevation"] = "42"           # numeric text is fine, as for the coordinates
        self.assertEqual(cc.check_config(cfg), [])
        for bad in ("high", 99999, None, True):
            cfg["elevation"] = bad
            self.assertEqual(len(cc.check_config(cfg)), 1)
            self.assertEqual(cfg["elevation"], 0)


    def test_bool_is_not_a_number(self):
        cfg = good_config()
        cfg["latitude"] = True
        self.assertEqual(len(cc.check_config(cfg)), 1)


class MotorTests(unittest.TestCase):
    def test_good_motor_config(self):
        cfg = good_motor()
        self.assertEqual(cc.check_motor_config(cfg), ([], []))
        self.assertEqual(cfg, good_motor())

    def test_unknown_keys_survive(self):
        cfg = good_motor()
        cfg["something_else"] = [1, 2]
        cfg["sun_seconds"] = -5
        cc.check_motor_config(cfg)
        self.assertEqual(cfg["something_else"], [1, 2])
        self.assertEqual(cfg["sun_seconds"], cc.DEFAULT_MOTOR["sun_seconds"])

    def test_bad_settings_use_defaults_with_warning(self):
        cfg = good_motor()
        cfg["move_timeout_open_ms"] = 5          # too small
        cfg["current_threshold"] = "550"         # text
        cfg["heat_toggle_temp"] = "warm"         # not a number
        del cfg["sun_seconds"]                   # missing
        warnings, errors = cc.check_motor_config(cfg)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 4)
        for key in ("move_timeout_open_ms", "current_threshold", "heat_toggle_temp", "sun_seconds"):
            self.assertEqual(cfg[key], cc.DEFAULT_MOTOR[key])

    def test_missing_pin_section_is_fatal(self):
        cfg = good_motor()
        del cfg["pin"]["relay"]
        warnings, errors = cc.check_motor_config(cfg)
        self.assertEqual(len(errors), 1)
        self.assertTrue("pin.relay is missing" in errors[0])

    def test_no_pin_section_at_all(self):
        cfg = good_motor()
        del cfg["pin"]
        self.assertEqual(len(cc.check_motor_config(cfg)[1]), 1)

    def test_bad_pin_values_are_fatal(self):
        cfg = good_motor()
        cfg["pin"]["i2c"]["sda"] = "21"
        cfg["pin"]["ibt"]["in1"] = 99
        del cfg["pin"]["temp"]["data"]
        errors = cc.check_motor_config(cfg)[1]
        self.assertEqual(len(errors), 3)

    def test_shared_pin_only_warns(self):
        # for example l_en and r_en of the IBT-2 tied to one GPIO: legitimate, must still boot
        cfg = good_motor()
        cfg["pin"]["ibt"]["r_en"] = cfg["pin"]["ibt"]["l_en"]
        warnings, errors = cc.check_motor_config(cfg)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertTrue("is used by both" in warnings[0])

    def test_decimal_heat_threshold_is_kept(self):
        cfg = good_motor()
        cfg["heat_toggle_temp"] = 34.5
        self.assertEqual(cc.check_motor_config(cfg), ([], []))
        self.assertEqual(cfg["heat_toggle_temp"], 34.5)


class FileTests(unittest.TestCase):
    def test_missing_file(self):
        cfg, warnings = cc.load_config("/tmp/does_not_exist_config.json")
        self.assertEqual(cfg["ssid"], "")
        self.assertTrue("cannot read" in warnings[0] and "Running offline" in warnings[0])
        cfg, warnings, errors = cc.load_motor_config("/tmp/does_not_exist_motor.json")
        self.assertEqual(len(errors), 1)

    def test_broken_json_is_reported_clearly(self):
        write("/tmp/cc_bad.json", '{\n "current_threshold": 550,\n "pin": {')
        cfg, warnings, errors = cc.load_motor_config("/tmp/cc_bad.json")
        self.assertEqual(cfg, {})
        self.assertEqual(len(errors), 1)
        self.assertTrue("invalid JSON" in errors[0] and "missing comma" in errors[0])

    def test_missing_comma_between_entries(self):
        # CPython rejects this; MicroPython's JSON parser accepts it (the board loads the repo's
        # motor_config.json, which has this mistake). Either way a file with no pins is not usable.
        write("/tmp/cc_comma.json", '{\n "current_threshold": 550\n "pin": {}\n}')
        cfg, warnings, errors = cc.load_motor_config("/tmp/cc_comma.json")
        self.assertTrue(len(errors) >= 1)

    def test_not_an_object(self):
        write("/tmp/cc_list.json", "[1, 2]")
        self.assertTrue("top level" in cc.load_motor_config("/tmp/cc_list.json")[2][0])

    def test_good_files_load(self):
        write("/tmp/cc_motor.json", json.dumps(good_motor()))
        write("/tmp/cc_config.json", json.dumps(good_config()))
        cfg, warnings, errors = cc.load_motor_config("/tmp/cc_motor.json")
        self.assertEqual((warnings, errors), ([], []))
        self.assertEqual(cfg["pin"]["ibt"]["r_en"], 11)
        cfg, warnings = cc.load_config("/tmp/cc_config.json")
        self.assertEqual(warnings, [])
        self.assertEqual(cfg["ssid"], "coop")

    def test_invalid_config_json_runs_offline(self):
        write("/tmp/cc_bad_config.json", "{ nope")
        cfg, warnings = cc.load_config("/tmp/cc_bad_config.json")
        self.assertEqual(cfg["ssid"], "")
        self.assertEqual(cfg["latitude"], None)
        self.assertTrue("invalid JSON" in warnings[0])

    def test_report_file_round_trip(self):
        cc.REPORT_FILE = "/tmp/cc_report.txt"
        cc.save_report(["a problem", "another"])
        with open(cc.REPORT_FILE) as f:
            self.assertEqual(f.read(), "a problem\nanother")
        cc.clear_report()
        with self.assertRaises(OSError):
            open(cc.REPORT_FILE)
        cc.clear_report()  # clearing twice is fine


if __name__ == "__main__":
    unittest.main()
