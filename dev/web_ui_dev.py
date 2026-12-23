"""Run the coop web UI on a PC with fake hardware, for checking in a browser.

    micropython dev/web_ui_dev.py [port]      (default port 8080)

Uses the real web_ui.py (page template, request parsing, routing). Buttons change
the fake state below, and the page shows the result. Logs show at the bottom of the page.
Not for the board: keep this file out of ESP32/.
"""
import sys, time, socket
sys.path.insert(0, "ESP32")
import web_ui
import status
import sun_calc
from time_utils import offset_minutes

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
# optional second argument HH:MM pretends it is that time of day, to see the status cards at any hour:
#   micropython dev/web_ui_dev.py 8080 16:20
FAKE_CLOCK = None
if len(sys.argv) > 2:
    h, m = sys.argv[2].split(":")
    FAKE_CLOCK = int(h) * 3600 + int(m) * 60

LAT, LNG, ELEV = 40.741895, -73.989308, 42            # the real sun times for these coordinates are used
FAILSAFE_C2O, FAILSAFE_O2C = 7 * 3600, 22 * 3600 + 30 * 60
TEMP_F = 33.3


def padding(sunset):
    return (FAILSAFE_O2C - sunset) * .33 if sunset < FAILSAFE_O2C else 0


def sun_times(offset_days):
    t = time.localtime(time.mktime(time.localtime()[:3] + (12, 0, 0, 0, 0)) + offset_days * 86400)
    return sun_calc.local_seconds(t[0], t[1], t[2], LAT, LNG, offset_minutes(t[0], t[1], t[2]), ELEV)

S = {
    "door": "close", "failsafe": True, "heat": False, "light": False,
    "cfg": {"current_threshold": 1200, "move_timeout_open_ms": 9000, "move_timeout_close_ms": 8000,
            "sun_seconds": 50400, "heat_toggle_temp": 35},
    # newest last; same format as main.py's log()
    "logs": [
        "[12/5 04:00:07] [INFO] Attempting scheduled time sync for mday 5",
        "[12/5 04:00:08] [INFO] Time synced successfully",
        "[12/5 05:18:35] [WARN] Temp read returned None (heat relay on: False)",
        "[12/5 06:50:04] Opening door",
        "[12/5 06:50:04] Action: open Retries: 0",
        "[12/5 06:50:27] move complete",
        "[12/5 06:50:27] Action open complete. State: open",
        "[12/5 06:52:04] [TIMER] Cooldown expired - actions allowed again.",
        "[12/5 15:10:20] [INFO] Turning light on for sunset supplement for 1782 seconds",
        "[12/5 16:35:25] [ERROR] Sun cache 2027/1 failed after 6 days: HTTP 429 for 2027-01-07..2027-01-09",
    ],
}

def log(msg):
    t = time.localtime()
    S["logs"].append(f"[{t[1]}/{t[2]} {t[3]:02}:{t[4]:02}:{t[5]:02}] {msg}")
    del S["logs"][:-60]
    print(msg)

def onoff(v):
    return "ON" if v else "OFF"

class DevHandlers:
    with open("ESP32/favicon.ico", "rb") as _f:
        favicon = _f.read()

    def page(self):
        t = time.localtime()
        c = S["cfg"]
        now_sec = FAKE_CLOCK if FAKE_CLOCK is not None else t[3] * 3600 + t[4] * 60 + t[5]
        today, tomorrow = sun_times(0), sun_times(1)
        cards = status.build(
            now_sec, S["door"], S["light"], S["heat"], TEMP_F, 4, True, today, tomorrow,
            (FAILSAFE_C2O, FAILSAFE_O2C) if S["failsafe"] else None,
            S["failsafe"], FAILSAFE_C2O, FAILSAFE_O2C, c["sun_seconds"], c["heat_toggle_temp"], padding)
        pad = padding(today[1])
        state = {
            "date_str": f"{t[0]:04d}-{t[1]:02d}-{t[2]:02d}",
            "local_time_str": f"{now_sec // 3600:02d}:{now_sec % 3600 // 60:02d}:{now_sec % 60:02d}",
            "local_time_seconds": now_sec,
            "sunrise_str": web_ui.fmt_clock(today[0]), "sunset_str": web_ui.fmt_clock(today[1]),
            "padding_seconds": pad,
            "close_seconds": today[1] + pad + 600,
            "failsafe_open_str": "7:00AM", "failsafe_close_str": "10:30PM",
            "sync_time_str": 5, "cached_months": 12, "sun_source": "cache 2026",
            "current_threshold": c["current_threshold"],
            "move_timeout_open_ms": c["move_timeout_open_ms"],
            "move_timeout_close_ms": c["move_timeout_close_ms"],
            "sun_seconds": c["sun_seconds"], "heat_toggle_temp": c["heat_toggle_temp"],
            "current_current": 42, "heat_status": onoff(S["heat"]), "light_status": onoff(S["light"]),
            "log_html": "<br>".join(S["logs"][::-1]),
            "internal_temperature": 98.6, "ds_temperature": 70.2, "out_ds_temperature": TEMP_F,
            "free_memory": 101.5, "failsafe": S["failsafe"], "reset_cause": 1,
            "last_highest_average_mv": 777, "recent_action_flag": False,
        }
        state.update(cards)
        return web_ui.render_page(state)

    def status(self):
        return {"door": S["door"], "current_mv": 42}

    def action(self, name):
        if name in ("open", "close", "stop"):
            log(f"[INFO] Sending {name}")
            if name != "stop":
                S["door"] = name
        elif name == "toggle_door":
            S["door"] = "close" if S["door"] in ("open", "opening", "openblocked") else "open"
            log(f"[INFO] Sending {S['door']}, door card clicked (fake)")
        elif name == "sync":
            log("[INFO] Time synced successfully (fake)")
        elif name == "failsafe":
            S["failsafe"] = not S["failsafe"]
        elif name == "toggle_heat":
            S["heat"] = not S["heat"]
            log(f"[INFO] Heat {'on, kept on for at least 15 minutes' if S['heat'] else 'off'}, switched by hand (web page)")
        elif name == "toggle_light":
            S["light"] = not S["light"]
            log(f"[INFO] Light {'on, kept on for at least 15 minutes' if S['light'] else 'off'}, switched by hand (web page)")
        elif name == "reset":
            log("[INFO] machine.reset() would run here (ignored)")

    def update_settings(self, settings):
        for key, val in settings.items():
            if val != S["cfg"].get(key):
                S["cfg"][key] = val
                log(f"{key} updated")

h = DevHandlers()
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(socket.getaddrinfo("0.0.0.0", PORT)[0][-1])
s.listen(1)
print(f"Open http://localhost:{PORT}/   (Ctrl+C to stop)")
while True:
    cl, _ = s.accept()
    try:
        req = cl.recv(1024).decode()
        for chunk in web_ui.handle_request(req, h):
            # The board sends the page with no status line (HTTP/0.9). Browsers on
            # non-80 ports reject that, so add one here for the browser only.
            if isinstance(chunk, str) and chunk.startswith("<!DOCTYPE"):
                chunk = "HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n\r\n" + chunk
            cl.sendall(chunk)
    except Exception as e:
        print("request error:", e)
    finally:
        cl.close()
