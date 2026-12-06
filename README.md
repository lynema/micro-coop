# micro-coop
Some micropython microcontroller work to automate a chicken coop!

This project started with a T-PicoC3 from Liligo and then evolved into running on a ESP32-S3-DevKitC-1-N8R2 Development Board.  After experiencing WiFi connection troubles with the S3, it moved to the ESP32-C6.  Currently, the ESP32-C6 is my recommendation.

There is going to be a lot of code that are unnecessary and unwanted.  Everything could use a cleanup.  For those getting into microcontrolers, this should provide a decent demo of some functionality they can provide.

# Features
- Actuates a door at sunrise and sunset
- - Amperage-sensor-driven obstruction detection
- Heater function via relay switch
- Light that will provide a consistent amount of "daylight" per day

## Code features
- HTML page for status and manual function
- Caches sunrise/sunset data
- Watchdog and website down detection for added peice of mind

# Hardware list
## Automatic door function
- Teyleten Robot BTS7960 43A High Power H-Bridge DC Motor Driver
- USB-C PD Trigger Board Module PD/QC Decoy Board
- Electric Stroke Linear Actuator 900N
- CJMCU-219 INA219 I2C Interface
- DS3231 RTC

## For the lights and heater
- DS18B20 Temperature Sensor
- Relay Board - 4 Gang - only use 2 though
- RJ45 Network Port Adapter(Horizontal Socket) PCB Board Kit

# Testing locally
`ESP32/main.py` can't run on a PC as a whole: it imports chip modules (`machine`, `network`, `esp32`, ...). The logic that matters is in separate files with no hardware imports, and those can be tested on a normal computer. Nothing here touches the board.

## What you need
- Python 3. The tests use only the standard library.
- Recommended: the MicroPython "unix" port, because the board runs MicroPython and a few things differ (dictionary order, how floats print, missing modules). Running both catches the differences. On Arch/CachyOS:
  ```
  paru -S micropython
  micropython -m mip install unittest     # once; installs to ~/.micropython/lib
  ```

## Run the tests
From the `ESP32` folder:
```
cd ESP32
python3 door.py              # the door rules have their self-tests at the bottom of the file
python3 web_ui_test.py
python3 config_check_test.py
python3 sun_data_test.py
```
Then the same four with `micropython` instead of `python3`. Each test file ends with `OK` (`door.py` prints `All tests passed.`).

| File | What it checks |
| --- | --- |
| `door.py` | When the door opens and closes, including the failsafe times and the close time shown on the page |
| `web_ui_test.py` | The web page: request parsing, every route, form fields, the page template, the rounding and N/A rules |
| `config_check_test.py` | Validation of `config.json` and `motor_config.json`: bad JSON, pins, ranges, defaults, the optional `elevation` and `sun_download` settings |
| `sun_data_test.py` | The sunrise/sunset calculation checked against a full year of real API data, the month-by-month cache (download one request at a time, resume after a failure, replace only when due), daylight saving shifts, and the fallback to calculation |

Things to know:
- `sun_data_test.py` compares against real API data saved in `dev/fixtures/` (New York, 2026 and 2027). Those tests are skipped if the folder is missing. The project assumes US Eastern time throughout, so the fixtures do too.
- The tests write temporary files to `/tmp`. They never read your real `config.json` or `motor_config.json`.
- `ds3231_gen_test.py` and `suntimetest.py` are older bench scripts for the hardware and don't run on a PC.
- MicroPython's `unittest` has only some of the assert methods. `assertEqual`, `assertTrue`, `assertIn` and `assertRaises` work; `assertLess`, `assertGreater` and `assertNotIn` don't, so the tests stay within what works.

## Try the web page in a browser
From the repo root:
```
micropython dev/web_ui_dev.py          # then open http://localhost:8080  (optional argument: a port)
```
This runs the real `web_ui.py` with made-up hardware. The buttons change fake state and the Logs card shows what happened, so you can look at the page and try every button. Press Ctrl+C to stop it. Notes:
- It needs `micropython`. The server sends text straight over its sockets, which MicroPython allows and standard Python does not.
- The demo adds a status line to the page that the board doesn't send. Browsers refuse a page without one on any port except 80.
- It is for your PC only. Don't upload `dev/` to the board.

## Quick checks without the board
```
micropython -c "compile(open('ESP32/main.py').read(), 'main.py', 'exec')"    # syntax, as MicroPython sees it
ruff check --select F821,F822,F823,E9 ESP32/main.py ESP32/web_ui.py ESP32/sun_data_utils.py ESP32/sun_calc.py ESP32/time_utils.py ESP32/config_check.py ESP32/door.py    # undefined names (ruff is optional)
```

## What a PC can't check
`main.py` itself, the real sensors, relays, motor and watchdog, free memory on the ESP32, and the HTTPS download. After uploading, load the web page and look at `Free mem` and the Logs card. A healthy board prints nothing in the main loop after startup except events: a door move, a light switching, the daily time sync, and the month-by-month download messages.

## What goes on the board
Upload the code that `main.py` uses: `main.py`, `web_ui.py`, `sun_data_utils.py`, `sun_calc.py`, `time_utils.py`, `config_check.py`, `door.py`, `motor_controller.py`, the drivers (`relay_controller.py`, `neo_pixel.py`, `temperature_sensor.py`, `ds18x20.py`, `onewire.py`, `ds3231_gen.py`, `current_sensor.py`, `ina219.py`), `favicon.ico`, and your own `config.json` and `motor_config.json`. Leave out the `*_test.py` files and the `dev/` folder. `config.json` holds the Wi-Fi password, so it isn't in the repo.

# This is not yet great

Under RP2040 you fill find some of the code that worked on the T-PicoC3.  When the rp2040 started to overheat (I likely shorted it out at some point), I moved to the S3 board.  That is where the funcional-for-me code is.  There's a few main.py backups from when this was in testing.  Things are functionally ok; the code is never done.

There are drivers and code that others have written.  They are mostly unmodified.  
