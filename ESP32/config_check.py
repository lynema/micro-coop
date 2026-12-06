"""Loading and validation for config.json and motor_config.json.

Kept out of main.py. No hardware imports, so it runs on a PC (see config_check_test.py).

Policy:
  motor_config.json  unreadable / invalid JSON / bad pins   -> errors (fatal: the board cannot be driven)
                     setting missing or out of range        -> warning, default used (door keeps working)
  config.json        unreadable / invalid / bad values      -> warning, offline defaults (door keeps
                                                               working on its failsafe schedule)
Values are fixed in place, so keys this module does not know about are kept when main.py
rewrites motor_config.json.
"""
import json

REPORT_FILE = "config_error.txt"

# Same values as the motor_config.json shipped in the repo.
DEFAULT_MOTOR = {
    "move_timeout_open_ms": 55000,
    "move_timeout_close_ms": 55000,
    "sun_seconds": 36000,
    "heat_toggle_temp": 20,
    "current_threshold": 550,
}
MOTOR_LIMITS = {  # setting -> (min, max), whole numbers only
    "move_timeout_open_ms": (1000, 600000),
    "move_timeout_close_ms": (1000, 600000),
    "sun_seconds": (0, 86400),
    "heat_toggle_temp": (-40, 120),
    "current_threshold": (1, 100000),
}
PIN_SECTIONS = {
    "i2c": ("sda", "sdc"),
    "ibt": ("in1", "in2", "l_en", "r_en"),
    "temp": ("data",),
    "relay": ("light", "heat"),
    "pixel": ("din",),
}
MAX_PIN = 48


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _as_number(v):
    """A number, or text such as "40.74" (the coordinates only ever went into a URL, so quoted
    values worked before). Returns None if v is neither. The stored value is not changed."""
    if _is_num(v):
        return v
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def read_json(path):
    """Return (dict, None), or (None, message) if the file cannot be used."""
    try:
        with open(path) as f:
            data = json.load(f)
    except OSError as e:
        return None, f"{path}: cannot read ({e})"
    except ValueError as e:
        return None, f"{path}: invalid JSON ({e}). Look for a missing comma, quote or brace"
    if not isinstance(data, dict):
        return None, f"{path}: the top level must be a JSON object"
    return data, None


def check_config(cfg, name="config.json"):
    """Fix cfg in place. Returns a list of warnings."""
    warnings = []
    for key, lo, hi in (("latitude", -90, 90), ("longitude", -180, 180)):
        v = cfg.get(key)
        n = _as_number(v)
        if not (n is not None and lo <= n <= hi):
            warnings.append(f"{name}: {key} must be a number from {lo} to {hi}, got {repr(v)}. "
                            "Sunrise/sunset will not be fetched")
            cfg[key] = None
    ssid = cfg.get("ssid")
    if not (isinstance(ssid, str) and 0 < len(ssid.encode()) <= 32):
        warnings.append(f"{name}: ssid must be text of 1 to 32 bytes, got {repr(ssid)}. "
                        "Running offline")
        cfg["ssid"] = ""
    password = cfg.get("password")
    if not (isinstance(password, str) and len(password) <= 63):
        warnings.append(f"{name}: password must be text of at most 63 characters (empty for an open network)")
        cfg["password"] = ""
    # optional: download sunrise/sunset from the web (on by default). "sun_download": false switches it
    # off; the times are then calculated, or read from cache files copied onto the board.
    v = cfg.get("sun_download", True)
    if not isinstance(v, bool):
        warnings.append(f"{name}: sun_download must be true or false, got {repr(v)}. Using true")
        v = True
    cfg["sun_download"] = v
    # optional: metres above sea level, only used when sunrise/sunset has to be calculated
    if "elevation" in cfg:
        n = _as_number(cfg["elevation"])
        if not (n is not None and -500 <= n <= 9000):
            warnings.append(f"{name}: elevation must be a number of metres from -500 to 9000, got "
                            f"{repr(cfg['elevation'])}. Using 0")
            cfg["elevation"] = 0
    else:
        cfg["elevation"] = 0
    return warnings


def check_motor_config(cfg, name="motor_config.json"):
    """Fix settings in place. Returns (warnings, errors); errors mean the board cannot run."""
    warnings, errors = [], []
    for key, (lo, hi) in MOTOR_LIMITS.items():
        v = cfg.get(key)
        # the temperature is compared with a float reading, so a hand-edited 34.5 always worked
        right_type = _is_num(v) if key == "heat_toggle_temp" else _is_int(v)
        if not (right_type and lo <= v <= hi):
            warnings.append(f"{name}: {key} must be a number from {lo} to {hi}, got {repr(v)}. "
                            f"Using {DEFAULT_MOTOR[key]}")
            cfg[key] = DEFAULT_MOTOR[key]

    pins = cfg.get("pin")
    if not isinstance(pins, dict):
        errors.append(f"{name}: missing the \"pin\" section")
        return warnings, errors
    used = {}
    for section, keys in PIN_SECTIONS.items():
        group = pins.get(section)
        if not isinstance(group, dict):
            errors.append(f"{name}: pin.{section} is missing")
            continue
        for key in keys:
            v = group.get(key)
            label = section + "." + key
            if not (_is_int(v) and 0 <= v <= MAX_PIN):
                errors.append(f"{name}: pin {label} must be a whole number from 0 to {MAX_PIN}, got {repr(v)}")
            elif v in used:
                # a warning, not an error: tying two pins together on purpose (for example the two
                # IBT-2 enable pins l_en and r_en to one GPIO) works, and must not stop the boot
                warnings.append(f"{name}: pin {v} is used by both {used[v]} and {label}")
            else:
                used[v] = label
    return warnings, errors


def load_config(path):
    """config.json -> (dict, warnings). Never fatal."""
    cfg, err = read_json(path)
    if err:
        cfg = {}
        warnings = [err + ". Running offline"]
    else:
        warnings = []
    return cfg, warnings + check_config(cfg, path)


def load_motor_config(path):
    """motor_config.json -> (dict, warnings, errors)."""
    cfg, err = read_json(path)
    if err:
        return {}, [], [err]
    warnings, errors = check_motor_config(cfg, path)
    return cfg, warnings, errors


def save_report(errors):
    """Keep fatal errors in a file, since the RAM log is lost when the board resets."""
    try:
        with open(REPORT_FILE, "w") as f:
            f.write("\n".join(errors))
    except OSError:
        pass


def clear_report():
    try:
        import os
        os.remove(REPORT_FILE)
    except OSError:
        pass
