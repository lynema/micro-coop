def auto_check(
    now_sec,
    sunrise_sec,
    sunset_sec,
    FAILSAFE,
    MAX_CLOSED_TO_OPEN,
    MAX_OPEN_TO_CLOSED
):

    OPEN_STATE = "open"
    CLOSE_STATE = "close"

    OPENING_MSG = "Opening door"
    CLOSING_MSG = "Closing door"

    FAILSAFE_DAYTIME_MSG = "[FAILSAFE] Keeping door open during scheduled daytime"

    FAILSAFE_NIGHTTIME_MSG = "[FAILSAFE] Keeping door closed during scheduled nighttime"

    mod_seconds = now_sec % 86400

    effective_open = (
        min(sunrise_sec, MAX_CLOSED_TO_OPEN)
        if FAILSAFE else sunrise_sec
    )

    effective_close = (
        min(sunset_sec, MAX_OPEN_TO_CLOSED)
        if FAILSAFE else sunset_sec
    )

    open_window = (
        effective_open - 600 <= mod_seconds < effective_open + 600
    )

    close_window = (
        effective_close + 600 <= mod_seconds < effective_close + 1200
    )

    daytime = (
        effective_open + 600 <= mod_seconds < effective_close + 600
    )

    if open_window:
        return (OPEN_STATE, OPENING_MSG)

    elif close_window:
        return (CLOSE_STATE, CLOSING_MSG)

    elif not FAILSAFE:
        return None

    elif daytime:
        return (OPEN_STATE, FAILSAFE_DAYTIME_MSG)

    return (CLOSE_STATE, FAILSAFE_NIGHTTIME_MSG)


def open_start_sec(sunrise_sec, FAILSAFE, MAX_CLOSED_TO_OPEN):
    """Second of the day when the open window starts (same rule as auto_check): 10 minutes
    before sunrise, or before the failsafe open time if that is earlier."""
    effective_open = min(sunrise_sec, MAX_CLOSED_TO_OPEN) if FAILSAFE else sunrise_sec
    return effective_open - 600


def close_start_sec(padded_sunset_sec, FAILSAFE, MAX_OPEN_TO_CLOSED):
    """Second of the day when the close window opens (same rule as auto_check).

    padded_sunset_sec is sunset plus the sunset supplement, as passed to auto_check.
    """
    effective_close = min(padded_sunset_sec, MAX_OPEN_TO_CLOSED) if FAILSAFE else padded_sunset_sec
    return effective_close + 600


if __name__ == "__main__":

    # open_start_sec must agree with auto_check's open window (no failsafe, so only the window opens it)
    _t = open_start_sec(5000, False, 0)
    assert _t == 4400
    assert auto_check(_t, 5000, 10000, False, 0, 0) == ("open", "Opening door")
    assert auto_check(_t - 1, 5000, 10000, False, 0, 0) is None
    assert open_start_sec(5000, True, 3000) == 2400      # the failsafe open time wins when it is earlier
    assert open_start_sec(5000, True, 9000) == 4400      # ...and never makes it later
    assert open_start_sec(5000, False, 3000) == 4400

    # close_start_sec must agree with auto_check's close window
    for _failsafe in (False, True):
        _t = close_start_sec(10000, _failsafe, 20000)
        assert auto_check(_t, 0, 10000, _failsafe, 0, 20000) == ("close", "Closing door")
        assert auto_check(_t - 1, 0, 10000, False, 0, 20000) is None
    assert close_start_sec(30000, True, 20000) == 20600   # failsafe caps late sunsets
    assert close_start_sec(30000, False, 20000) == 30600

    # now_sec,sunrise_sec,sunset_sec,
    # FAILSAFE,MAX_CLOSED_TO_OPEN,MAX_OPEN_TO_CLOSED

    # ------------------------------------------------------------
    # BASIC SUNRISE OPEN
    # ------------------------------------------------------------

    print(auto_check(1000, 1000, 2000, False, 0, 0))
    assert auto_check(
        1000, 1000, 2000,
        False, 0, 0
    ) == ("open", "Opening door")


    # ------------------------------------------------------------
    # BASIC SUNSET CLOSE
    # ------------------------------------------------------------

    print(auto_check(2600, 0, 2000, False, 0, 3000))
    assert auto_check(
        2600, 0, 2000,
        False, 0, 3000
    ) == ("close", "Closing door")

    # ------------------------------------------------------------
    # FAILSAFE EARLIER OPEN TIME WINS
    # ------------------------------------------------------------

    print(auto_check(1400, 5000, 10000, True, 1000, 20000))

    assert auto_check(
        1200, 5000, 10000,
        True, 1000, 20000
    ) == (
        "open",
        "Opening door"
    )

    # ------------------------------------------------------------
    # FAILSAFE NIGHTTIME CLOSED
    # ------------------------------------------------------------

    print(auto_check(1000, 5000, 10000, True, 2000, 20000))
    assert auto_check(
        1000, 5000, 10000,
        True, 2000, 20000
    ) == (
        "close",
        "[FAILSAFE] Keeping door closed during scheduled nighttime"
    )

    # ------------------------------------------------------------
    # FAILSAFE DAYTIME STATE
    # ------------------------------------------------------------

    print(auto_check(7000, 5000, 10000, True, 2000, 20000))
    assert auto_check(
        7000, 5000, 10000,
        True, 2000, 20000
    ) == (
        "open",
        "[FAILSAFE] Keeping door open during scheduled daytime"
    )

    # ------------------------------------------------------------
    # FAILSAFE EARLIER OPEN TIME WINS
    # ------------------------------------------------------------

    print(auto_check(2000, 5000, 10000, True, 1000, 20000))
    assert auto_check(
        1400, 5000, 10000,
        True, 1000, 20000
    ) == (
        "open",
        "Opening door"
    )

    # ------------------------------------------------------------
    # FAILSAFE EARLIER CLOSE TIME WINS
    # ------------------------------------------------------------

    print(auto_check(2600, 0, 5000, True, 0, 2000))
    assert auto_check(
        2600, 0, 5000,
        True, 0, 2000
    ) == (
        "close",
        "Closing door"
    )

    # ------------------------------------------------------------
    # REGRESSION:
    # sunrise open should NOT re-close before failsafe open
    # ------------------------------------------------------------

    print(auto_check(
        6*3600 + 23*60,
        5*3600 + 54*60,
        20*3600,
        True,
        7*3600,
        21*3600
    ))

    assert auto_check(
        6*3600 + 23*60,
        5*3600 + 54*60,
        20*3600,
        True,
        7*3600,
        21*3600
    ) == (
        "open",
        "[FAILSAFE] Keeping door open during scheduled daytime"
    )

    # ------------------------------------------------------------
    # EXACT OPEN WINDOW LOWER BOUNDARY
    # ------------------------------------------------------------

    print(auto_check(4400, 5000, 10000, False, 0, 0))
    assert auto_check(
        4400, 5000, 10000,
        False, 0, 0
    ) == (
        "open",
        "Opening door"
    )

    # ------------------------------------------------------------
    # EXACT CLOSE WINDOW LOWER BOUNDARY
    # ------------------------------------------------------------

    print(auto_check(10600, 5000, 10000, False, 0, 0))
    assert auto_check(
        10600, 5000, 10000,
        False, 0, 0
    ) == (
        "close",
        "Closing door"
    )
    
    # ------------------------------------------------------------
    # NONE WHEN NO FAILSAFE AND OUTSIDE NORMAL WINDOWS FOR RISE/SET
    # ------------------------------------------------------------
    
    assert auto_check(
        2000, 0, 2000,
        False, 0, 0
    ) == None

    assert auto_check(
        50000, 5000, 10000,
        False, 0, 0
    ) == None

    print("All tests passed.")