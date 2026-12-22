"""Generate and load per-pin drive estimates from a reference key's timing trials."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

if __package__:
    from .drive_estimates import confirmed_ms, estimate_at, reference_levels
    from .key_timing import calibration_inputs, duties, timing_directory
    from .pin_map import DEFAULT_MAP, read_pin_map, unique_fields
else:
    from drive_estimates import confirmed_ms, estimate_at, reference_levels
    from key_timing import calibration_inputs, duties, timing_directory
    from pin_map import DEFAULT_MAP, read_pin_map, unique_fields


DEFAULT_RETURN_MS = 50


def drive_map_path(map_path):
    return map_path.with_name(map_path.stem + "_drive.json")


def calibrated_keys(pins):
    return [key for key, route in pins.routes.items()
            if route and route[0] in pins.enabled_ports and key in pins.min_pwm and key in pins.max_pwm]


def reference_source(map_path, pins, key):
    if type(key) is not int or key not in calibrated_keys(pins):
        raise ValueError(f"Reference key {key} requires an enabled pin and both measured PWM limits")
    inputs = calibration_inputs(pins, key)
    directory = timing_directory(map_path)
    problems = []
    published = directory / f"key{key}.json"
    for path in (published, directory / f"key{key}.pending.json"):
        try:
            raw = path.read_bytes()
            record = json.loads(raw, object_pairs_hook=unique_fields)
            levels = reference_levels(record, inputs)
            if path == published and (record["status"] != "complete" or
                                      any(None in level.values() for level in levels.values())):
                raise ValueError("published timing record is incomplete")
        except FileNotFoundError:
            continue
        except (ValueError, KeyError, TypeError) as error:
            problems.append(f"{path.name}: {error}")
            continue
        doublets = {}
        for name, level in levels.items():
            on = level["on"]
            if on is None:
                continue
            result = record["levels"].get(name, {}).get("short_off", {})
            gap = confirmed_ms(result, "short_off", record["settings"]["trials"], on, on,
                               field="shortest_reliable_ms")
            if gap is not None:
                doublets[name] = dict(on_ms=on, off_ms=gap, onset_to_onset_ms=on + gap)
        return dict(file=path.relative_to(map_path.parent).as_posix(), sha256=hashlib.sha256(raw).hexdigest(),
                    status=record["status"], inputs=inputs, levels=levels, observed_short_pairs=doublets)
    reason = ", ".join(problems) if problems else f"no trials in {directory}"
    raise ValueError(f"No usable timing reference for key {key} ({reason})")


def pin_row(pins, key, levels):
    port, output = pins.routes[key]
    low, high = pins.min_pwm[key], pins.max_pwm[key]
    row = dict(port=port, output=output, min_pwm_percent=low, max_pwm_percent=high)
    for name, duty in duties(calibration_inputs(pins, key)).items():
        timing = estimate_at(levels, low, high, duty, DEFAULT_RETURN_MS)
        row[name] = [duty, timing.on, timing.short_off, timing.held_off]
    return row


def generate_drive_map(map_path, reference_key=37):
    map_path = Path(map_path)
    pins = read_pin_map(map_path)
    source = reference_source(map_path, pins, reference_key)
    metadata = dict(version=1, calibration_pulse_ms=pins.pulse_ms, reference=source,
                    method="Piecewise linear interpolation at equal positions in each pin's calibrated PWM range.",
                    reference_pwm="reference_min + (pwm - min) * (reference_max - reference_min) / (max - min)",
                    interpolation="Round up to whole milliseconds. A single-duty target uses the soft reference.",
                    fallback_off_ms=DEFAULT_RETURN_MS,
                    missing_phase="Interpolate between confirmed anchors. Outside their range, use 100 ms on, "
                                  "50 ms short return, or the greater of 50 ms and the short return for a held key.",
                    held_return="For a gate longer than the estimated short strike, playback uses the greater "
                                "of the short and held returns.",
                    row_fields=["pwm_percent", "on_ms", "short_off_ms", "held_off_ms"])
    # One row per pin keeps routes, PWM limits and the timing estimates readable together.
    header = json.dumps(metadata, indent=2)
    rows = [f'    "{key}": {json.dumps(pin_row(pins, key, source["levels"]))}'
            for key in calibrated_keys(pins)]
    contents = header[:-2] + ',\n  "keys": {\n' + ",\n".join(rows) + "\n  }\n}\n"
    path = drive_map_path(map_path)
    out = tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False)
    tmp = Path(out.name)
    try:
        with out:
            out.write(contents)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def load_drive_map(map_path, pins):
    """Return an estimate at every integer duty for pins whose calibration still matches."""
    map_path = Path(map_path)
    path = drive_map_path(map_path)
    try:
        data = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
        if (data["version"] != 1 or data["calibration_pulse_ms"] != pins.pulse_ms or
                data["fallback_off_ms"] != DEFAULT_RETURN_MS):
            raise ValueError("version or calibration settings changed")
        source = data["reference"]
        if reference_source(map_path, pins, source["inputs"]["key"]) != source:
            raise ValueError("the reference key's timing calibration changed")
        rows = data["keys"]
        if not isinstance(rows, dict):
            raise ValueError("invalid pin rows")
    except FileNotFoundError:
        return {}
    except (KeyError, TypeError, ValueError) as error:
        print(f"Ignoring {path.name}: {error}. Regenerate it with drive_map.py.", file=sys.stderr)
        return {}
    levels = source["levels"]
    estimates = {}
    for key in calibrated_keys(pins):
        if rows.get(str(key)) == pin_row(pins, key, levels):
            low, high = pins.min_pwm[key], pins.max_pwm[key]
            estimates[key + 20] = {duty: estimate_at(levels, low, high, duty, DEFAULT_RETURN_MS)
                                   for duty in range(low, high + 1)}
    return estimates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP, help="physical pin map")
    parser.add_argument("--reference-key", type=int, default=37, help="measured reference key (default 37)")
    args = parser.parse_args()
    try:
        path = generate_drive_map(args.map, args.reference_key)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Drive map error: {error}\n")
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
