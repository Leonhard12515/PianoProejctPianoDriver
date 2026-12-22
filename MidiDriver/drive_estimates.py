"""Transfer verified timing recommendations between keys by normalized PWM duty."""

if __package__:
    from .key_timing import LEVELS, MAX_GAP_MS, Timing, duties
    from .pin_map import KEY_COUNT, MAX_PULSE_MS
else:
    from key_timing import LEVELS, MAX_GAP_MS, Timing, duties
    from pin_map import KEY_COUNT, MAX_PULSE_MS


def within(value, low, high):
    return type(value) is int and low <= value <= high


def confirmed_ms(result, phase, trials, first_on=None, second_on=None, *, field="playback_ms"):
    """Use a reported setting only when its own complete trial batch confirms it."""
    if (not isinstance(result, dict) or phase not in ("on", "short_off", "held_off")
            or type(trials) is not int or trials < 2):
        return None
    ms = result.get(field)
    if not within(ms, 1, MAX_PULSE_MS if phase == "on" else MAX_GAP_MS):
        return None
    candidates = result.get("candidates")
    batch = candidates.get(str(ms)) if isinstance(candidates, dict) else None
    if not isinstance(batch, dict) or batch.get("passes") != trials:
        return None
    takes = batch.get("trials")
    if not isinstance(takes, list) or len(takes) != trials:
        return None
    for take in takes:
        if (not isinstance(take, dict) or take.get("passed") is not True
                or take.get("source") not in ("listener", "microphone") or take.get("control_clear") is not True
                or take.get("control_skipped") != 0 or take.get("control_clipped") is not False
                or take.get("first_on_ms") != (ms if phase == "on" else first_on)):
            return None
        if phase != "on" and (
            first_on is None or second_on is None or take.get("second_due_ms") != first_on + ms
            or take.get("second_on_ms") != second_on or take.get("pair_skipped") != 0
            or take.get("pair_clipped") is not False
        ):
            return None
    return ms


def reference_levels(record, inputs):
    """Extract supported phases, including completed batches of an unfinished run.

    The saved inputs must match the current reference key's route and PWM calibration.
    Missing or unconfirmed phases are None. An unusable reference raises ValueError.
    """
    if (not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1
            or record.get("status") not in ("complete", "inconclusive", "in_progress")
            or not isinstance(inputs, dict) or record.get("inputs") != inputs):
        raise ValueError("The timing reference must match the key's current wiring and calibration.")
    route = inputs.get("route")
    low, high = inputs.get("min_pwm_percent"), inputs.get("max_pwm_percent")
    if (not within(inputs.get("key"), 1, KEY_COUNT) or not isinstance(route, list) or len(route) != 2
            or not within(route[0], 1, 8) or not within(route[1], 0, 15)
            or not within(low, 1, 100) or not within(high, low, 100)
            or not within(inputs.get("calibration_pulse_ms"), 1, MAX_PULSE_MS)):
        raise ValueError("Invalid timing reference pin or PWM calibration.")

    settings = record.get("settings")
    measured = record.get("levels")
    if not isinstance(settings, dict) or not isinstance(measured, dict):
        raise ValueError("Timing reference is missing trial settings or measured levels.")
    trials, held = settings.get("trials"), settings.get("held_ms")
    if type(trials) is not int or trials < 2:
        raise ValueError("A timing reference needs at least two trials per setting.")
    if not within(held, 150, 500):
        held = None
    levels = {}
    for name, duty in duties(inputs).items():
        level = measured.get(name, {})
        if not isinstance(level, dict) or (level and level.get("pwm_percent") != duty):
            raise ValueError(f"The {name} timing reference has an unexpected PWM setting.")
        on = confirmed_ms(level.get("on"), "on", trials)
        levels[name] = {
            "pwm_percent": duty,
            "on": on,
            "short_off": confirmed_ms(level.get("short_off"), "short_off", trials, on, on),
            "held_off": confirmed_ms(level.get("held_off"), "held_off", trials, held, on),
        }

    on_duties = {v["pwm_percent"] for v in levels.values() if v["on"] is not None}
    if len(on_duties) < 2 or all(v["short_off"] is None for v in levels.values()):
        raise ValueError("The timing reference needs two confirmed strike duties and one confirmed short return.")
    return levels


def estimate_at(levels, low, high, pwm, fallback_off):
    """Predict timing at an integer duty in this key's calibrated range.

    Source and target use the same relative position between soft and loud. A
    single-duty target uses the soft reference. Outside the supported interval
    of a phase use its fallback rather than extrapolating a measured slope.
    """
    if (not within(low, 1, 100) or not within(high, low, 100) or not within(pwm, low, high)
            or not within(fallback_off, 1, MAX_GAP_MS)):
        raise ValueError("Invalid target PWM range, duty, or return interval.")
    soft, loud = levels["soft"]["pwm_percent"], levels["loud"]["pwm_percent"]
    # This fraction gives the equivalent source PWM without rounding away the
    # measured midpoint or adding floating point error at an exact anchor.
    denominator = max(1, high - low)
    numerator = soft * denominator + (pwm - low) * (loud - soft)

    def interpolate(phase, fallback):
        left_duty = left_ms = None
        for name in LEVELS:
            level = levels[name]
            ms = level[phase]
            if ms is None:
                continue
            duty = level["pwm_percent"] * denominator
            if numerator == duty:
                return ms
            if numerator < duty:
                if left_duty is None:
                    return fallback
                width = duty - left_duty
                weighted = left_ms * (duty - numerator) + ms * (numerator - left_duty)
                return (weighted + width - 1) // width
            left_duty, left_ms = duty, ms
        return fallback

    on = interpolate("on", MAX_PULSE_MS)
    short = interpolate("short_off", fallback_off)
    held = interpolate("held_off", max(short, fallback_off))
    return Timing(on, short, held)
