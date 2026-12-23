"""Web UI for the coop door.

Nothing here touches hardware or main.py globals, so it runs on a normal PC
for testing. main.py supplies a `handlers` object with:

    page()                    -> str, full HTML page
    status()                  -> dict, returned as JSON by GET /status
    action(name)              -> run a button action (see ACTIONS)
    update_settings(settings) -> dict of setting name -> int from the form
    favicon                   -> bytes, served for GET /favicon.ico
"""
import json, socket, sys

ACTIONS = ("open", "close", "stop", "sync", "failsafe", "toggle_heat", "toggle_light", "toggle_door", "reset")
ROUND_KEYS = ("internal_temperature", "ds_temperature", "out_ds_temperature", "free_memory")
SETTING_KEYS = ("current_threshold", "move_timeout_open_ms", "move_timeout_close_ms", "heat_toggle_temp", "sun_seconds")

# Static head + CSS, sent as its own chunk (never passed through str.format, so braces are plain).
# Self-contained: no external fonts, scripts or images. Follows the browser's light/dark setting.
PAGE_HEAD = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Coop Door</title><style>
:root{color-scheme:light dark;--bg:#f2f5f8;--card:#fff;--fg:#1c2530;--mut:#68758a;--line:#dce2ea;--acc:#2f6fed;--bad:#d13b3b;--ok:#1d8f4e}
@media(prefers-color-scheme:dark){:root{--bg:#11151b;--card:#1a212a;--fg:#e5eaf0;--mut:#8995a6;--line:#2a3340;--acc:#5b8def;--bad:#d84f4f;--ok:#23a45c}}
*{box-sizing:border-box}
body{margin:0;padding:12px;background:var(--bg);color:var(--fg);font:15px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.w{max-width:780px;margin:0 auto}
h1{font-size:1.35em;margin:6px 2px 12px}
h2{font-size:.75em;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:0 0 10px}
.c{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:12px}
.top{display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:12px}
.top h1{margin:6px 2px 0}
.tm{text-align:right;color:var(--mut);line-height:1.25}.tm b{color:var(--fg);font-size:1.25em}
.sg{display:grid;grid-template-columns:repeat(auto-fit,minmax(215px,1fr));gap:12px;margin-bottom:12px}
.sg .c{margin:0}
.s{border-left:5px solid var(--line);display:flex;flex-direction:column}
.k{cursor:pointer}
.hint{color:var(--mut);text-align:center}
.act{margin-top:auto;padding-top:12px;display:flex;flex-direction:column;gap:8px}
.row{display:flex;gap:8px}.row button{flex:1}
.s.s-green{border-left-color:var(--ok)}.s.s-amber{border-left-color:#e0a800}.s.s-orange{border-left-color:#e2603a}.s.s-red{border-left-color:var(--bad)}
.big{font-size:1.8em;font-weight:700;line-height:1.15;margin:0 0 6px}
.s p{margin:0}.s small{color:var(--mut)}
button{font:inherit;padding:10px 8px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);cursor:pointer}
button:hover{border-color:var(--acc)}
.p{background:var(--acc);border-color:var(--acc);color:#fff}
.d{color:var(--bad);border-color:var(--bad)}
.on{background:var(--ok);border-color:var(--ok);color:#fff}
.off{background:var(--bad);border-color:var(--bad);color:#fff}
.f{display:grid;gap:10px;margin-bottom:12px}
label{display:flex;align-items:center;justify-content:space-between;gap:14px;color:var(--mut)}
.f+.p{width:100%}
input{width:9em;padding:9px;text-align:right;font:inherit;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--fg)}
dl{display:grid;grid-template-columns:1fr auto;gap:7px 14px;margin:0}
dt{color:var(--mut)}dt small{display:block;font-size:.8em;opacity:.8}
dd{margin:0;text-align:right;font-weight:600}
.l{font:12px/1.55 ui-monospace,Menlo,Consolas,monospace;max-height:15.5em;overflow-y:auto;word-break:break-word}
</style></head>"""

# Body, filled with PAGE.format(**state). Every {name} must exist in the state dict.
# Form field names and button values are parsed by parse_action/parse_settings; keep them in sync.
PAGE = """<body><div class="w">
<div class="top"><h1>Auto Coop Door</h1><div class="tm"><b>{local_time_str}</b><br><small>{date_str}</small></div></div>
<form action="/" method="get">
<div class="sg">
<div class="c s k {s_door_cls}" onclick="if(!event.target.closest('button'))location='/?action=toggle_door'"><h2>Door</h2><div class="big">{s_door}</div><p>{s_door_next}</p>
<div class="act"><div class="row"><button class="p" name="action" value="open">Open</button><button class="p" name="action" value="close">Close</button><button name="action" value="stop">Stop</button></div>
<div class="row"><button class="{failsafe_cls}" name="action" value="failsafe">{failsafe_label}</button></div></div></div>
<div class="c s k {s_light_cls}" onclick="if(!event.target.closest('button'))location='/?action=toggle_light'"><h2>Light</h2><div class="big">{s_light}</div><p>{s_light_next}</p>
<div class="act"><small class="hint">{light_hint}</small></div></div>
<div class="c s k {s_heat_cls}" onclick="if(!event.target.closest('button'))location='/?action=toggle_heat'"><h2>Heat</h2><div class="big">{s_heat_temp}</div><p><b>{s_heat}</b>, {s_heat_next}</p><small>{s_heat_age}</small>
<div class="act"><small class="hint">{heat_hint}</small></div></div>
</div>
<div class="c"><h2>System</h2><div class="row"><button name="action" value="sync">Sync Time</button><button class="d" name="action" value="reset" onclick="return confirm('Reset the controller?')">Reset()</button></div></div>
</form>
<div class="c"><h2>Logs</h2><div class="l">{log_html}</div></div>
<div class="c"><h2>Schedule</h2><dl>
<dt>Sunrise<small>Door opens between 10m before and 10m after</small></dt><dd>{sunrise_str}</dd>
<dt>Sunset</dt><dd>{sunset_str}</dd>
<dt>Sun times from<small>Cache (year downloaded) or calculated when the cache has no entry</small></dt><dd>{sun_source}</dd>
<dt>Sunset supplement<small>Extra time added after sunset</small></dt><dd>{padding_str}</dd>
<dt>Door closes<small>10m after sunset plus supplement (capped by the failsafe close time when FAILSAFE is on), within a 10m window</small></dt><dd>{close_time_str}</dd>
<dt>Failsafe open by<small>If failsafe, maintain open the door by sunrise or</small></dt><dd>{failsafe_open_str}</dd>
<dt>Failsafe closed by<small>If failsafe, maintain closed the door by sunset</small></dt><dd>{failsafe_close_str}</dd>
<dt>Recent action cooldown</dt><dd>{recent_action_flag}</dd>
<dt>Last sync mday</dt><dd>{sync_time_str}</dd>
<dt>Months cached<small>Of 12, kept for the year</small></dt><dd>{cached_months} of 12</dd>
<dt>Local time seconds</dt><dd>{local_time_seconds}</dd>
</dl></div>
<div class="c"><h2>Device</h2><dl>
<dt>Current current</dt><dd>{current_current} mV</dd>
<dt>Last highest average current</dt><dd>{last_highest_average_mv} mV</dd>
<dt>MCU temp</dt><dd>{internal_temperature}F</dd>
<dt>DS3231 temp</dt><dd>{ds_temperature}F</dd>
<dt>DS18X20 temp</dt><dd>{out_ds_temperature}F</dd>
<dt>Last reset</dt><dd>{reset_cause}</dd>
<dt>Free mem</dt><dd>{free_memory}KB</dd>
</dl></div>
<form action="/" method="get">
<div class="c"><h2>Settings</h2><div class="f">
<label>Current Threshold<input name="current_threshold" type="number" value="{current_threshold}"></label>
<label>Timeout Open (ms)<input name="move_timeout_open_ms" type="number" value="{move_timeout_open_ms}"></label>
<label>Timeout Close (ms)<input name="move_timeout_close_ms" type="number" value="{move_timeout_close_ms}"></label>
<label>Minimum light per day (seconds)<input name="sun_seconds" type="number" value="{sun_seconds}"></label>
<label>Heat on below this temp<input name="heat_toggle_temp" type="number" value="{heat_toggle_temp}"></label>
</div><button class="p" type="submit" name="Update Settings" value="1">Update Settings</button></div>
</form>
</div></body></html>"""

REDIRECT = "HTTP/1.0 302 Found\r\nLocation: /\r\n\r\n"


def fmt_ms(seconds):
    """1782.4 -> '29m 42s'"""
    s = int(seconds)
    return f"{s // 60}m {s % 60:02d}s"


def fmt_clock(seconds):
    """Second of the day -> '5:14:42 PM'"""
    s = int(seconds) % 86400
    h = s // 3600
    return f"{h % 12 or 12}:{(s % 3600) // 60:02d}:{s % 60:02d} {'AM' if h < 12 else 'PM'}"


def render_page(state):
    """Page body (everything after PAGE_HEAD).

    state needs one key for every {placeholder} in PAGE, except the derived ones built here:
    padding_str and close_time_str (from padding_seconds and close_seconds) and the
    failsafe_cls and failsafe_label (from failsafe) and the light_hint and heat_hint texts (from
    light_status and heat_status).
    """
    state["failsafe_cls"] = "on" if state["failsafe"] else "off"
    # each toggle button says what is now and what pressing it does
    state["failsafe_label"] = "Failsafe ON: switch off" if state["failsafe"] else "Failsafe OFF: switch on"
    state["heat_hint"] = "Click to switch off" if state["heat_status"] == "ON" else "Click to switch on"
    state["light_hint"] = "Click to switch off" if state["light_status"] == "ON" else "Click to switch on"
    # None means no sun data for today
    state["padding_str"] = "+" + fmt_ms(state["padding_seconds"]) if state["padding_seconds"] is not None else "N/A"
    state["close_time_str"] = fmt_clock(state["close_seconds"]) if state["close_seconds"] is not None else "N/A"
    for key in ROUND_KEYS:
        if isinstance(state.get(key), float):
            state[key] = f"{state[key]:.1f}"  # round() still prints long floats on MicroPython
    return PAGE.format(**state)


def parse_action(req):
    """Return the first matching button action in the request, or None."""
    for name in ACTIONS:
        if f"action={name}" in req:
            return name
    return None


def parse_settings(req):
    """Return {name: int} from the settings form, only if Update Settings was pressed."""
    settings = {}
    if 'Update+Settings' in req:
        for key in SETTING_KEYS:
            if f"{key}=" in req:
                try:
                    settings[key] = int(req.split(f"{key}=")[1].split("&")[0])
                except ValueError:
                    pass
    return settings


def handle_request(req, handlers):
    """Run one HTTP request against the handlers. Returns a list of chunks (str or bytes) to send."""
    if 'GET /?' in req:
        action = parse_action(req)
        if action:
            handlers.action(action)
        settings = parse_settings(req)
        if settings:
            handlers.update_settings(settings)
        return [REDIRECT]
    elif 'GET /status' in req:
        return ["HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n",
                json.dumps(handlers.status())]
    elif 'GET /ping' in req:
        return ["HTTP/1.0 200 OK\r\nContent-Type: text/plain\r\n\r\npong"]
    elif 'GET /favicon.ico' in req:
        return [b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: image/x-icon\r\n"
                b"Cache-Control: public, max-age=31536000\r\n"
                b"Connection: close\r\n\r\n",
                handlers.favicon]
    return [PAGE_HEAD, handlers.page()]  # two chunks so the CSS is never copied into a bigger string


def serve(handlers, log, port=80):
    s = socket.socket()
    try:
        addr = socket.getaddrinfo('0.0.0.0', port)[0][-1]
        s.bind(addr)
        s.listen(1)
        log(f"[INFO] Web server started on port {port}")
        while True:
            cl, addr = s.accept()
            try:
                cl.settimeout(5)  # a client that connects and sends nothing must not hang the server
                req = cl.recv(1024).decode()
                for chunk in handle_request(req, handlers):
                    cl.sendall(chunk)
            except Exception as e:
                # one bad request (sensor glitch while building the page, bad client) must not stop the server
                log(f"[ERROR] Web request failed: {type(e).__name__}: {e}")
                try:
                    cl.sendall("HTTP/1.0 500 Internal Server Error\r\n\r\nError, see log")
                except Exception:
                    pass
            finally:
                cl.close()
    except Exception as e:
        log(f"[ERROR] Serve crashed: {e}")
        sys.print_exception(e)
    finally:
        s.close()
