"""Playback recommendations for the physical keys measured by calibrate_timing.py."""

import json
from dataclasses import dataclass

if __package__:
    from .pin_map import MAX_PULSE_MS
else:
    from pin_map import MAX_PULSE_MS


LEVELS = ("soft", "medium", "loud")
MAX_GAP_MS = 300


def timing_directory(map_path):
    return map_path.with_name(map_path.stem + "_timing")


def calibration_inputs(pins, key):
    return dict(key=key, route=list(pins.routes[key]), min_pwm_percent=pins.min_pwm[key],
                max_pwm_percent=pins.max_pwm[key], calibration_pulse_ms=pins.pulse_ms)


def duties(inputs):
    low, high = inputs["min_pwm_percent"], inputs["max_pwm_percent"]
    return dict(zip(LEVELS, (low, round((low + high) / 2), high)))


@dataclass(frozen=True)
class Timing:
    on: int
    short_off: int
    held_off: int

    def gap(self, duration):
        # Only gates up to the tested short strike use its return estimate.
        return self.short_off if duration <= self.on else max(self.short_off, self.held_off)


def timing_at(anchors, pwm):
    """Between measured duties use the more conservative of the two neighbors."""
    low = anchors[max(d for d in anchors if d <= pwm)]
    high = anchors[min(d for d in anchors if d >= pwm)]
    on = max(low.on, high.on)
    return Timing(on, max(low.gap(on), high.gap(on)), max(low.held_off, high.held_off))


def load_timing(map_path, pins):
    profiles = {}
    for key, route in pins.routes.items():
        if not route or route[0] not in pins.enabled_ports or key not in pins.min_pwm or key not in pins.max_pwm:
            continue
        path = timing_directory(map_path) / f"key{key}.json"
        if not path.exists():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf8"))
            inputs = calibration_inputs(pins, key)
            if record["version"] != 1 or record["inputs"] != inputs or record["status"] != "complete":
                continue
            anchors = {}
            for name, duty in duties(inputs).items():
                level = record["levels"][name]
                values = [level[phase]["playback_ms"] for phase in ("on", "short_off", "held_off")]
                if level["pwm_percent"] != duty or not all(
                    type(ms) is int and 1 <= ms <= limit
                    for ms, limit in zip(values, (MAX_PULSE_MS, MAX_GAP_MS, MAX_GAP_MS))
                ):
                    raise ValueError("invalid measured duty or recommendation")
                anchors[duty] = Timing(*values)
            profiles[key + 20] = anchors
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError(f"Invalid timing profile {path}: {error}") from error
    return profiles
