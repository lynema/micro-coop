# ESP32 SIDE: Wi-Fi, Scheduler, Web UI, UART Master
import network, socket, time, urequests, machine, json, os, ntptime
from machine import UART, RTC, WDT, Timer, I2C, Pin, PWM
import _thread
from time_utils import is_dst, get_est_offset, parse_time, today_times
from sun_data_utils import load_sun_data, manage_cache, cached_months
import uasyncio as asyncio
import sys
import esp32
import gc
import web_ui
import config_check
import status

from ds3231_gen import *
from motor_controller import MotorController
from current_sensor import CurrentSensor
from neo_pixel import NeoPixelController
from temperature_sensor import DS18B20Sensor
from relay_controller import Relay
from door import auto_check, close_start_sec

log_buffer = []
MAX_LOG_LINES = 60
FAILSAFE=True
HTML_SERVER_RUNNING=False

FAILSAFE_OPEN_TO_CLOSED = 22 * 3600 + 30 * 60   # 10:30 PM
FAILSAFE_CLOSED_TO_OPEN = 7 * 3600             # 7:00 AM

wdt = machine.WDT(timeout=300000)

# Track recent door action status with a timer flag
recent_action_flag = False
recent_action_timer = None

def disable_deep_sleep():
    machine.deepsleep(0)  # Disable deep sleep completely in this case

def log(msg):
    timestamp = time.localtime()
    entry = f"[{timestamp[1]}/{timestamp[2]} {timestamp[3]:02}:{timestamp[4]:02}:{timestamp[5]:02}] {msg}"
    print(entry)
    #if send_uart_log: send_uart(f"log {msg}")
    log_buffer.append(entry)
    if len(log_buffer) > MAX_LOG_LINES:
        log_buffer.pop(0)

CONFIG_FILE = "config.json"
MOTOR_CONFIG_FILE = "motor_config.json"
config, _config_warnings = config_check.load_config(CONFIG_FILE)
motor_config, _motor_warnings, _motor_errors = config_check.load_motor_config(MOTOR_CONFIG_FILE)
for _p in _config_warnings + _motor_warnings:
    log(f"[WARN] {_p}")
if _motor_errors:
    for _p in _motor_errors:
        log(f"[ERROR] {_p}")
    config_check.save_report(_motor_errors)  # also written to config_error.txt
    raise ValueError("motor_config.json is not usable: " + "; ".join(_motor_errors))
config_check.clear_report()
LAT, LNG = config["latitude"], config["longitude"]
ELEV = config["elevation"]  # metres, only used when sunrise/sunset has to be calculated
SUN_DOWNLOAD = config["sun_download"]  # on by default; "sun_download": false in config.json turns it off
SSID, PASSWORD = config["ssid"], config["password"]

def get_pins(config, device, required_keys):
    device_pins = config.get("pin", {}).get(device)
    if not device_pins:
        raise ValueError(f"Device '{device}' not found in pin config")
    
    pins = {}
    for key in required_keys:
        if key not in device_pins:
            raise ValueError(f"Missing pin '{key}' for device '{device}'")
        pins[key] = device_pins[key]
    return pins

i2c_pins = {}
ibt_pins = {}
temp_pins = {}
relay_pins = {}
neo_pixel_pins = {}

try:
    i2c_pins = get_pins(motor_config, "i2c", ["sda", "sdc"])
    ibt_pins = get_pins(motor_config, "ibt", ["in1", "in2", "l_en", "r_en"])
    temp_pins = get_pins(motor_config, "temp", ["data"])
    relay_pins = get_pins(motor_config, "relay", ["light", "heat"])
    neo_pixel_pins = get_pins(motor_config, "pixel", ["din"])

    
except ValueError as e:
    print("Configuration error:", e)
    log(f"[ERROR] Configuration error: {e}")
    
#t-picoc3 i2c = I2C(0, sda=Pin(24), scl=Pin(21))
#i2c = I2C(0, sda=Pin(i2c_pins["sda"], Pin.OUT), scl=Pin(i2c_pins["sdc"], Pin.OUT), freq=10000) 
i2c = I2C(0, sda=Pin(i2c_pins["sda"]), scl=Pin(i2c_pins["sdc"]), freq=100000) 

current_sensor = None
try:
    current_sensor = CurrentSensor(i2c)
except OSError as e:
    log(f"[ERROR] Configuration error with current sensor: {e}")
    
motor_controller = MotorController(
    #t-picoc3 in1_pin=14, in2_pin=15, l_en_pin=16, r_en_pin=17,
    in1_pin=ibt_pins["in1"], in2_pin=ibt_pins["in2"], l_en_pin=ibt_pins["l_en"], r_en_pin=ibt_pins["r_en"], 
    current_sensor=current_sensor, move_timeout_open_ms=motor_config["move_timeout_open_ms"],
    move_timeout_close_ms=motor_config["move_timeout_close_ms"], current_threshold=motor_config["current_threshold"]
)

np = NeoPixelController(neo_pixel_pins["din"], brightness=0.1)

rtc_ds = None
try:
    rtc_ds = DS3231(i2c)
    time.sleep(0.5)
    rtc_ds.get_time()
except Exception as e:
    rtc_ds = None
    log(f"[ERROR] RTC_DS init: {e}")
    print(f"[ERROR] RTC_DS init: {e}")
    sys.print_exception(e)

temp_ds = None
try:
    temp_ds = DS18B20Sensor(data_pin_num=temp_pins["data"])
except Exception as e:
    temp_ds = None
    log(f"[ERROR] TEMP_DS: {e}")
    print(f"[ERROR] TEMP_DS: {e}")
    sys.print_exception(e)

heat = None
light = None
heat = Relay("heat", relay_pins["heat"], False)
light = Relay("light", relay_pins["light"], False)


#for pin in relay_pins:

def reset_recent_action_flag(_=None):
    global recent_action_flag
    recent_action_flag = False
    log("[TIMER] Cooldown expired - actions allowed again.")

def start_recent_action_timer():
    global recent_action_flag, recent_action_timer
    recent_action_flag = True

    if recent_action_timer:
        recent_action_timer.deinit()

    recent_action_timer = Timer(0)  # or Timer(1)
    recent_action_timer.init(mode=Timer.ONE_SHOT, period=120_000, callback=reset_recent_action_flag)  # 2 min

# UART to RP2040 #uart = UART(1, baudrate=38400, tx=7, rx=6, cts=5, rts=4)

LAST_NTP_SYNC_MDAY = 0
rtc_sys = RTC()

def get_sunset_padding_time(sunset_sec):
    global FAILSAFE_OPEN_TO_CLOSED
    return (FAILSAFE_OPEN_TO_CLOSED - sunset_sec) * .33  if sunset_sec < FAILSAFE_OPEN_TO_CLOSED else 0

def seconds_to_time(seconds):
    seconds %= 86400
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    suffix = "AM" if hours < 12 else "PM"
    hours = hours % 12
    if hours == 0:
        hours = 12
    return f"{hours}:{minutes:02d}{suffix}"

def sync_time():
    global config, LAST_NTP_SYNC_MDAY
    try:
        ntptime.settime()
        tm = time.localtime(time.time() + get_est_offset())
        rtc_sys.datetime((tm[0], tm[1], tm[2], tm[6], tm[3], tm[4], tm[5], 0))
        if rtc_ds: rtc_ds.set_time(tm)
        last_ntp_sync = f"{tm[0]:04d}-{tm[1]:02d}-{tm[2]:02d} {tm[3]:02d}:{tm[4]:02d}:{tm[5]:02d}"
        LAST_NTP_SYNC_MDAY = tm[2]
        log("[INFO] Time synced successfully")
        return True
    except Exception as e:
        log(f"[ERROR] NTP sync failed: {e}")
        return False
    
    
def restore_time_from_ds3231():
    tm = rtc_ds.get_time()  # (year, month, mday, hour, min, sec, wday, yday)
    rtc_sys.datetime((tm[0], tm[1], tm[2], tm[6], tm[3], tm[4], tm[5], 0))
    log("[INFO] System time restored from DS3231")
    
def run_motor_thread(action):
    try:
        motor_controller.safe_move(action, log)
    except Exception as e:
        # safe_move only stops the motor on its normal exit paths, so stop it here
        motor_controller.motor_stop()
        motor_controller.door_state = "stopped"  # lets the next auto check try again
        log(f"[ERROR] Motor {action} failed, motor stopped: {type(e).__name__}: {e}")
        sys.print_exception(e)

RESET_FILE = "last_reset.txt"

def reset_device(reason):
    """Save the reason and recent log lines (the RAM log is lost on reset), then reset."""
    log(f"[WARN] Resetting: {reason}")
    try:
        with open(RESET_FILE, "w") as f:
            f.write("\n".join(log_buffer[-12:]))
    except Exception as e:
        print(f"could not save reset reason: {e}")
    machine.reset()

def log_previous_reset():
    """At startup, put the lines saved by reset_device back into the log, once."""
    try:
        with open(RESET_FILE) as f:
            saved = f.read()
        os.remove(RESET_FILE)
        log("[BOOT] Log saved before the last reset:")
        for line in saved.split("\n"):
            log_buffer.append("    " + line)
        del log_buffer[:-MAX_LOG_LINES]  # log() only trims one line per call, so keep the cap here
    except OSError:
        pass  # no saved reset reason (power-up, watchdog, or crash)
    except Exception as e:
        log(f"[ERROR] Could not read {RESET_FILE}: {e}")

# --- UART Interface ---
def send_uart(line, retry_count=0, log_response=True):
    if line in ("open", "close"):
            start_recent_action_timer()
            _thread.start_new_thread(run_motor_thread, (line,))
            return("ack\n")
    elif line == "stop":
        motor_controller.motor_stop()
        return ("ack\n")
    elif line == "status":
        return (f"{motor_controller.door_state}\n")
    elif line == "current":
        current_mv = current_sensor.get_current_ma()
        return (f"{current_mv}\n")
    elif line == "config":
        return (json.dumps(MOTOR_CONFIG_FILE) + "\n")
    else:
        commands = [
            "current_threshold",
            "move_timeout_open_ms",
            "move_timeout_close_ms",
            "sun_seconds",
            "heat_toggle_temp",
        ]
        for key in commands:
            if line.startswith(f"{key}:"):
                try:
                    val = int(line.split(":", 1)[1])
                    motor_config[key] = val
                    globals()[key.upper()] = val
                    setattr(motor_controller, key.upper(), val)

                    with open(MOTOR_CONFIG_FILE, "w") as f:
                        json.dump(motor_config, f)
                    log(f"{key} updated\n")
                except Exception as e:
                    log(f"invalid {key}: {e}\n")
                break

# --- NETWORK ---
WEBREPL_STARTED = False

def start_webrepl():
    """Upload and download files over Wi-Fi (WebREPL, port 8266). The password comes from webrepl_cfg.py,
    which lives only on the board (made with import webrepl_setup); without it WebREPL stays off."""
    global WEBREPL_STARTED
    if WEBREPL_STARTED:
        return
    WEBREPL_STARTED = True  # one try per boot: a missing setup would only fail again
    try:
        import webrepl_cfg  # noqa: F401  (just checking it exists; webrepl reads the password itself)
        import webrepl
        webrepl.start()
        log("[INFO] WebREPL started on port 8266")
    except ImportError as e:
        log(f"[INFO] WebREPL is off (not set up on this board): {e}")
    except Exception as e:
        log(f"[ERROR] WebREPL did not start: {e}")

def connect_wifi(wifi):
    global HTML_SERVER_RUNNING
    if not wifi.isconnected():
      log("[INFO] attempting wifi connection")
      wifi.active(False)
      time.sleep(1)  # Give it a moment
      wifi.active(True)
      wifi.disconnect()
      time.sleep(0.5)
      wifi.connect(SSID, PASSWORD)
      timeout = 6
      while not wifi.isconnected() and timeout > 0:
          time.sleep(1)
          timeout -= 1
    if wifi.isconnected() and not HTML_SERVER_RUNNING:
        _thread.start_new_thread(web_ui.serve, (web_handlers, log))
        HTML_SERVER_RUNNING = True
        log(f"[INFO] Web UI starting at http://{wifi.ifconfig()[0]}")
    if wifi.isconnected():
        start_webrepl()
    return wifi.ifconfig()[0] if wifi.isconnected() else None


# --- WEB UI (rendering and request handling live in web_ui.py) ---
def build_page_state():
    """Collect live values for web_ui.render_page. Must read globals at call time."""
    now = time.localtime()
    date_str = f"{now[0]:04d}-{now[1]:02d}-{now[2]:02d}"
    local_time_str = f"{now[3]:02d}:{now[4]:02d}:{now[5]:02d}"
    local_time_seconds = parse_time(local_time_str + " MIL")
    sun_data = load_sun_data(None, LAT, LNG, ELEV, SUN_DOWNLOAD)
    sunrise_seconds, sunset_seconds = today_times(sun_data)
    padding_seconds = close_seconds = None  # shown as N/A when there is no sun data for today
    if sunrise_seconds is not None and sunset_seconds is not None:
        padding_seconds = get_sunset_padding_time(sunset_seconds)
        close_seconds = close_start_sec(sunset_seconds + padding_seconds, FAILSAFE, FAILSAFE_OPEN_TO_CLOSED)
    current_current = "N/A"
    if current_sensor:
        current_current = current_sensor.get_current_ma()

    # the three status cards at the top: door, light, heat
    now_sec = now[3] * 3600 + now[4] * 60 + now[5]
    today = (sunrise_seconds, sunset_seconds) if sunrise_seconds is not None and sunset_seconds is not None else None
    tomorrow = None
    for rec in load_sun_data(None, LAT, LNG, ELEV, SUN_DOWNLOAD, 1).values():
        rise, sett = parse_time(rec["sunrise"]), parse_time(rec["sunset"])
        if rise is not None and sett is not None:
            tomorrow = (rise, sett)
    temp_age = None if last_temp_ms is None else time.ticks_diff(time.ticks_ms(), last_temp_ms) // 1000
    cards = status.build(
        now_sec, motor_controller.door_state, light.is_on(), heat.is_on(), last_temp_f, temp_age, bool(temp_ds),
        today, tomorrow,
        (FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED) if FAILSAFE else None,  # what the door follows without sun data
        FAILSAFE, FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED,
        motor_config["sun_seconds"], motor_config["heat_toggle_temp"], get_sunset_padding_time)
    state = {
        "date_str": date_str,
        "local_time_str": local_time_str,
        "local_time_seconds": local_time_seconds,
        "sunrise_str": sun_data.get(date_str, {}).get('sunrise', 'N/A'),
        "sunset_str": sun_data.get(date_str, {}).get('sunset', 'N/A'),
        "padding_seconds": padding_seconds,
        "close_seconds": close_seconds,
        "failsafe_open_str": seconds_to_time(FAILSAFE_CLOSED_TO_OPEN),
        "failsafe_close_str": seconds_to_time(FAILSAFE_OPEN_TO_CLOSED),
        "sync_time_str": LAST_NTP_SYNC_MDAY,
        "current_threshold": motor_config.get("current_threshold", "N/A"),
        "move_timeout_open_ms": motor_config.get("move_timeout_open_ms", "N/A"),
        "move_timeout_close_ms": motor_config.get("move_timeout_close_ms", "N/A"),
        "sun_seconds": motor_config.get("sun_seconds", "N/A"),
        "heat_toggle_temp": motor_config.get("heat_toggle_temp", "N/A"),
        "cached_months": cached_months(),
        "sun_source": sun_data.get(date_str, {}).get("source", "none"),
        "current_current": current_current,
        "heat_status": "ON" if heat.is_on() else "OFF",
        "light_status": "ON" if light.is_on() else "OFF",
        "log_html": '<br>'.join(log_buffer[::-1]),
        "internal_temperature": (esp32.mcu_temperature() * 9 / 5) + 32,
        "ds_temperature": (rtc_ds.temperature() * 9 / 5) + 32 if rtc_ds else None,
        "out_ds_temperature": last_temp_f,
        "free_memory": gc.mem_free() / 1024,
        "failsafe": FAILSAFE,
        "reset_cause": machine.reset_cause(),
        "last_highest_average_mv": motor_controller.last_higest_average_mv,
        "recent_action_flag": recent_action_flag,
    }
    state.update(cards)
    for key, since in (("s_light_next", hand_light_ms), ("s_heat_next", hand_heat_ms)):
        left = hand_hold_left_s(since)
        if left:
            state[key] = f"Switched by hand, kept for {(left + 59) // 60} more min"
    return state

# Read the favicon once at startup. It is cosmetic, so a missing file must not stop the controller.
try:
    with open("favicon.ico", "rb") as f:
        favicon_data = f.read()
except Exception as e:
    favicon_data = b""
    log(f"[ERROR] favicon.ico not loaded: {e}")

class WebHandlers:
    """Hardware-side callbacks used by web_ui.serve / web_ui.handle_request."""
    favicon = favicon_data

    def page(self):
        return web_ui.render_page(build_page_state())

    def status(self):
        return {"door": motor_controller.door_state, "current_mv": current_sensor.get_current_ma()}

    def action(self, name):
        global FAILSAFE, light_auto_on, hand_light_ms, hand_heat_ms
        if name in ("open", "close", "stop"):
            log(f"[INFO] Sending {name}")
            send_uart(name)
        elif name == "toggle_door":
            # a click on the door card: close it when it is open or opening, otherwise open it
            direction = "close" if motor_controller.door_state in ("open", "opening", "openblocked") else "open"
            log(f"[INFO] Sending {direction}, door card clicked (web page)")
            send_uart(direction)
        elif name == "sync":
            sync_time()
        elif name == "failsafe":
            FAILSAFE = not FAILSAFE
            log(f"[INFO] Failsafe {'on' if FAILSAFE else 'off'}, switched by hand (web page)")
        elif name == "toggle_heat":
            heat.toggle()
            hand_heat_ms = time.ticks_ms() if heat.is_on() else None  # only "on" is held; off lets the check decide
            log(f"[INFO] Heat {'on, kept on for at least 15 minutes' if heat.is_on() else 'off'}, switched by hand (web page)")
        elif name == "toggle_light":
            light.toggle()
            hand_light_ms = time.ticks_ms() if light.is_on() else None  # only "on" is held
            light_auto_on = False  # whoever switched it, it is no longer the schedule's doing
            log(f"[INFO] Light {'on, kept on for at least 15 minutes' if light.is_on() else 'off'}, switched by hand (web page)")
        elif name == "reset":
            reset_device("reset button on the web page")

    def update_settings(self, settings):
        for key, val in settings.items():
            if val != motor_config.get(key):
                send_uart(f"{key}:{val}")

web_handlers = WebHandlers()

def serve_health_check(ip):
    failure_count = 0
    while failure_count < 3:
        try:
            sock = socket.socket()
            sock.settimeout(3)
            sock.connect((ip, 80))
            sock.send(b"GET /ping HTTP/1.1\r\nHost: %s\r\n\r\n" % ip.encode())
            response = sock.recv(1024)
            #print(f"response {response}")
            sock.close()
            if b"pong" in response:
                return True
        except Exception as e:
            return False
        finally:
            time.sleep(2)
            failure_count+=1
    return False
    
        
async def check_serve_health(ip):
    if ip:
        if not serve_health_check(ip):
            reset_device("web server is not answering /ping")
    
_no_sun_data_logged = None  # (month, mday) of the last "no sun data" log, so it logs once a day

def sun_times_or_log(now, sun_data):
    """Today's (sunrise_sec, sunset_sec), or (None, None) with one error log per day if missing."""
    global _no_sun_data_logged
    sunrise_sec, sunset_sec = today_times(sun_data)
    if sunrise_sec is None or sunset_sec is None:
        day = (now[1], now[2])
        if _no_sun_data_logged != day:
            _no_sun_data_logged = day
            log(f"[ERROR] No sunrise/sunset data for {now[0]:04d}-{now[1]:02d}-{now[2]:02d}")
        return None, None
    return sunrise_sec, sunset_sec

async def auto_door_check(now, sun_data):
    global recent_action_flag, FAILSAFE, FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED
    now_sec = now[3]*3600 + now[4]*60 + now[5]
    sunrise_sec, sunset_sec = sun_times_or_log(now, sun_data)
    if sunrise_sec is None:
        if not FAILSAFE:
            return
        # No sun data: fall back to the failsafe schedule so the door still complies
        sunrise_sec, sunset_sec = FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED
    if not recent_action_flag:
        desired_door_state = auto_check(now_sec, sunrise_sec, sunset_sec + get_sunset_padding_time(sunset_sec)
, FAILSAFE, FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED)
        if desired_door_state != None and desired_door_state[0] != motor_controller.door_state:
            send_uart(desired_door_state[0])
            log(desired_door_state[1])
        
HAND_HOLD_MS = 15 * 60 * 1000  # a light or heat switched ON on the web page stays on at least this long
hand_light_ms = None  # when each was last switched by hand (None: never)
hand_heat_ms = None

def hand_hold_left_s(since_ms):
    """Seconds of the hand hold still to run (0 when it is over or was never set)."""
    if since_ms is None:
        return 0
    left = HAND_HOLD_MS - time.ticks_diff(time.ticks_ms(), since_ms)
    return left // 1000 if left > 0 else 0

last_temp_f = None   # last good outdoor reading and when it was taken; the web page shows these
last_temp_ms = None  # instead of reading the sensor itself, so the page never touches the 1-Wire bus

async def auto_temp_check(temp_relay):
    global temp_ds, last_temp_f, last_temp_ms
    if temp_ds:
        current_temp = temp_ds.read_fahrenheit()
        if current_temp is None:
            # DS18B20 read failed (CRC error); skip this cycle and keep relay state
            log(f"[WARN] Temp read returned None (heat relay on: {temp_relay.is_on()})")
            return
        last_temp_f, last_temp_ms = current_temp, time.ticks_ms()
        if hand_hold_left_s(hand_heat_ms):
            return  # switched by hand: the reading is kept for the page, the relay is left alone
        #turn this back off if the temp is a few degrees over the toggle temp
        if temp_relay.is_on() and motor_config["heat_toggle_temp"] + 5 < current_temp:
            temp_relay.off()
        elif not temp_relay.is_on() and current_temp < motor_config["heat_toggle_temp"]:
            temp_relay.on()
            
    
light_auto_on = False  # True while the light is on because this check switched it on, not someone by hand

async def auto_light_check(now, light_relay, sun_data):
    global light_auto_on
    if hand_hold_left_s(hand_light_ms):
        return  # switched by hand: left as set until the hold is over
    now_seconds = now[3]*3600 + now[4]*60 + now[5]
    sunrise_sec, sunset_sec = sun_times_or_log(now, sun_data)
    if sunrise_sec is None:
        # No sun data: the light windows can't be known, so leave it off
        if light_relay.is_on():
            light_relay.off()
            log("[INFO] Turning light off (no sun data)")
        return
    # the same spans and decisions the status card on the web page uses (status.py): the minimum light
    # per day, split evenly around the day, plus the dark time while the door is open
    spans = status.day_spans((sunrise_sec, sunset_sec), motor_config["sun_seconds"], FAILSAFE,
                             FAILSAFE_CLOSED_TO_OPEN, FAILSAFE_OPEN_TO_CLOSED, get_sunset_padding_time)
    door_open_dark = (motor_controller.door_state in status.DOOR_NOT_SHUT
                      and (now_seconds < sunrise_sec or now_seconds >= sunset_sec))
    action, message = status.light_decision(now_seconds, light_relay.is_on(), spans, light_auto_on, door_open_dark)
    if action == "on":
        light_relay.on()
        light_auto_on = True
    elif action == "off":
        light_relay.off()
        light_auto_on = False
    if message:
        log("[INFO] " + message)
        
RESET_CAUSES = {1: "power-on", 2: "hard reset", 3: "watchdog", 4: "deep sleep wake", 5: "soft reset"}
NTP_RETRY_MS = 10 * 60 * 1000
_next_ntp_try_ms = None

async def task_time_sync(now):
    global _next_ntp_try_ms
    if now[3] > 3:
        # != not <: with <, a last sync on the 31st blocked every sync until the next month ended
        if LAST_NTP_SYNC_MDAY != now[2]:
            if _next_ntp_try_ms is not None and time.ticks_diff(time.ticks_ms(), _next_ntp_try_ms) < 0:
                return  # a recent attempt failed, wait before blocking on NTP again
            log(f"[INFO] Attempting scheduled time sync for mday {now[2]}")
            if sync_time():
                _next_ntp_try_ms = None
            else:
                _next_ntp_try_ms = time.ticks_add(time.ticks_ms(), NTP_RETRY_MS)

# One failing check must not stop the others, so each runs inside run_check.
# The same error repeats every loop, so it is logged once, then at most every 10 minutes.
_check_errors = {}  # name -> [message, last_logged_ms, suppressed_count]

async def run_check(name, coro):
    try:
        await coro
    except MemoryError:
        raise  # the main loop resets the device for this
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        now_ms = time.ticks_ms()
        seen = _check_errors.get(name)
        if seen is None or seen[0] != msg or time.ticks_diff(now_ms, seen[1]) > 600000:
            extra = f" (repeated {seen[2]}x since last log)" if seen and seen[0] == msg and seen[2] else ""
            _check_errors[name] = [msg, now_ms, 0]
            log(f"[ERROR] {name}: {msg}{extra}")
            sys.print_exception(e)
        else:
            seen[2] += 1
          
async def main():
    print(f"Startup, last reset cause: {machine.reset_cause()}")
    wdt.feed()
    if rtc_ds:
        try:
            restore_time_from_ds3231()
        except Exception as e:
            log(f"[ERROR] Could not restore time from DS3231: {type(e).__name__}: {e}")
    log(f"[BOOT] Reset cause: {RESET_CAUSES.get(machine.reset_cause(), machine.reset_cause())}")
    log_previous_reset()
    np.show_color((255,0,0))
    ip = None
    wlan = network.WLAN(network.STA_IF)
    try:
        ip = connect_wifi(wlan)
        if ip:
            log(f"[INFO] Connected to Wi-Fi: {ip}")
            print(f"[INFO] Connected to Wi-Fi: {ip}")
            sync_time()
            # no cache download here: it runs in the main loop, after the door/temp/light checks,
            # so a slow or stuck download can never delay the first checks after a reset

        else:
            log(f"[WARN] Wi-Fi connection failed. Running in offline mode. {wlan.status()}")
            #wlan.ifconfig(('192.168.6.152', '255.255.255.0', '192.168.1.1', '8.8.8.8'))
    except Exception as e:
        log(f"[ERROR] Cannot initilize wifi: {e}")
        print(f"[ERROR] Cannot initilize wifi: {e}")
        sys.print_exception(e)

    time.sleep(5)
    while True:
        np.random_color()
        try:
            wdt.feed()
            gc.collect()  # once per pass: keeps the heap compact so the page and HTTPS requests find big free blocks
            #await update_status()
            now = time.localtime()
            sun_data = load_sun_data(log, LAT, LNG, ELEV, SUN_DOWNLOAD)

            tasks = [
                run_check("auto_door_check", auto_door_check(now, sun_data)),
                run_check("auto_temp_check", auto_temp_check(heat)),
                run_check("auto_light_check", auto_light_check(now, light, sun_data))
                ]
            if ip:
                tasks.append(run_check("task_time_sync", task_time_sync(now)))
                if SUN_DOWNLOAD:
                    tasks.append(run_check("manage_cache", manage_cache(now, LAT, LNG, log, wdt.feed)))
                tasks.append(run_check("check_serve_health", check_serve_health(ip)))
            
            await asyncio.gather(*tasks)
            new_ip = connect_wifi(wlan)
            if new_ip != ip:
                log(f"[INFO] Wi-Fi connected: {new_ip}" if new_ip else "[WARN] Wi-Fi connection lost")
            ip = new_ip
            await asyncio.sleep(7)
        

        except MemoryError:
            reset_device(f"MemoryError, free mem {gc.mem_free()} bytes")
        except Exception as e:
            log(f"[ERROR] Unexpected: {type(e).__name__}: {e}")
            print(f"[ERROR] Unexpected: {e}")
            sys.print_exception(e)
            await asyncio.sleep(7)
asyncio.run(main())
