"""Validate an 88-key JSON pin map and generate the Arduino's lookup table."""

import argparse
import json
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


DEFAULT_MAP = Path(__file__).with_name("pin_map.json")
DEFAULT_HEADER = DEFAULT_MAP.parent.parent / "PianoDriver" / "KeyPins.h"
KEY_COUNT = 88
DEFAULT_PULSE_MS = 10
MAX_PULSE_MS = 100  # Calibration uses constant-duty pulses through the automatic peak window.
MAX_PEAK_MS = 1_000  # Firmware MAX_HIT_MS for explicit bench strikes.
MAX_PEAK_HOLD_MS = 10_000  # Maximum requested KEY/HIT duration on the Uno.


@dataclass
class PinMap:
    enabled_ports: list[int]
    routes: dict[int, Optional[tuple[int, int]]]
    min_pwm: dict[int, int]
    pulse_ms: int
    max_pwm: dict[int, int] = field(default_factory=dict)


def unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"Duplicate JSON field {name!r}")
        fields[name] = value
    return fields


def read_pin_map(path):
    with path.open(encoding="utf-8-sig") as source:
        data = json.load(source, object_pairs_hook=unique_fields)
    return parse_pin_map(data)


def parse_pin_map(data):
    if not isinstance(data, dict) or set(data) - {"calibration_pulse_ms"} != {"enabled_ports", "keys"}:
        raise ValueError("Pin map needs enabled_ports and keys, with optional calibration_pulse_ms")
    pulse_ms = data.get("calibration_pulse_ms", DEFAULT_PULSE_MS)
    if type(pulse_ms) is not int or not 1 <= pulse_ms <= MAX_PULSE_MS:
        raise ValueError(f"calibration_pulse_ms must be an integer from 1 to {MAX_PULSE_MS}")
    ports = data["enabled_ports"]
    if not isinstance(ports, list) or any(type(p) is not int or not 1 <= p <= 8 for p in ports):
        raise ValueError("enabled_ports must list port numbers from 1 to 8")
    if len(set(ports)) != len(ports):
        raise ValueError("Repeated port in enabled_ports")

    keys = data["keys"]
    if not isinstance(keys, dict) or set(keys) != {str(k) for k in range(1, KEY_COUNT + 1)}:
        raise ValueError("Pin map needs exactly the numbered keys 1 through 88")
    routes = {}
    min_pwm = {}
    max_pwm = {}
    used = {}
    for key in range(1, KEY_COUNT + 1):
        route = keys[str(key)]
        if route is None:
            routes[key] = None
            continue
        if not isinstance(route, dict) or set(route) - {"min_pwm_percent", "max_pwm_percent"} != {"port", "output"}:
            raise ValueError(f"Key {key} needs port and output, with optional min_pwm_percent and max_pwm_percent, or null")
        for name, bounds in (("min_pwm_percent", min_pwm), ("max_pwm_percent", max_pwm)):
            value = route.get(name)
            if value is not None:
                if type(value) is not int or not 1 <= value <= 100:
                    raise ValueError(f"Key {key} needs {name} from 1 to 100, or null")
                bounds[key] = value
        if min_pwm.get(key, 1) > max_pwm.get(key, 100):
            raise ValueError(f"Key {key} has min_pwm_percent above max_pwm_percent")
        port, output = route["port"], route["output"]
        if type(port) is not int or not 1 <= port <= 8:
            raise ValueError(f"Key {key} needs an integer port from 1 to 8")
        if type(output) is not int or not 0 <= output <= 15:
            raise ValueError(f"Key {key} needs an integer output from 0 to 15")
        pin = (port, output)
        if pin in used:
            raise ValueError(f"Keys {used[pin]} and {key} both use port {port}, output {output}")
        used[pin] = key
        routes[key] = pin
    return PinMap(ports, routes, min_pwm, pulse_ms, max_pwm)


def save_threshold(path, key, value, original, pulse_ms, *, bound="min_pwm_percent"):
    """Merge one result into the latest validated map and commit it atomically."""
    from filelock import FileLock

    if bound not in ("min_pwm_percent", "max_pwm_percent"):
        raise ValueError(f"Unknown PWM bound {bound}")
    path = path.resolve()
    with FileLock(str(path) + ".lock", timeout=5):
        snapshot = path.read_bytes()
        data = json.loads(snapshot.decode("utf-8-sig"), object_pairs_hook=unique_fields)
        current = parse_pin_map(data)
        route = current.routes[key]
        if (route is None or route != original.routes[key] or route[0] not in current.enabled_ports
                or current.min_pwm.get(key) != original.min_pwm.get(key)
                or current.max_pwm.get(key) != original.max_pwm.get(key)):
            raise ValueError(f"Key {key}'s mapping or threshold changed during measurement; restart to use it")
        if current.pulse_ms != pulse_ms and (current.min_pwm or current.max_pwm or current.pulse_ms != original.pulse_ms):
            raise ValueError("The pin map uses a different calibration duration; measured thresholds cannot be mixed")
        data["keys"][str(key)][bound] = value
        data["calibration_pulse_ms"] = pulse_ms
        parse_pin_map(data)  # Validate the measured pair before replacing the file.
        # Match the human-editable layout: one complete route per line.
        rows = [f'    "{k}": {json.dumps(v)}' for k, v in data["keys"].items()]
        fields = []
        for name, value in data.items():
            encoded = "{\n" + ",\n".join(rows) + "\n  }" if name == "keys" else json.dumps(value)
            fields.append(f'  "{name}": {encoded}')
        contents = "{\n" + ",\n".join(fields) + "\n}\n"
        fd, name = tempfile.mkstemp(dir=path.parent)
        tmp_path = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(contents)
                output.flush()
                os.fsync(output.fileno())
            tmp_path.chmod(stat.S_IMODE(path.stat().st_mode))
            if path.read_bytes() != snapshot:
                raise ValueError("Pin map was edited during the save; restart to use the new version")
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)


def load_pin_map(path):
    """Return the enabled ports and physical routes used by the firmware."""
    pins = read_pin_map(path)
    return pins.enabled_ports, pins.routes


def firmware_header(ports, routes):
    mask = sum(1 << (port - 1) for port in ports)
    lines = [
        "// Generated by MidiDriver/pin_map.py. Edit the JSON pin map and regenerate.",
        "#pragma once",
        "#include <avr/pgmspace.h>",
        "",
        f"constexpr uint8_t POPULATED_PORTS = 0b{mask:08b};",
        f"constexpr uint8_t KEY_COUNT = {KEY_COUNT};",
        "struct KeyPin { uint8_t port, output; };",
        "const KeyPin KEY_PINS[KEY_COUNT] PROGMEM = {",
    ]
    for key, route in routes.items():
        port, output = route or (0, 0)
        lines.append(f"  {{{port}, {output}}},  // Key {key}")
    return "\n".join([*lines, "};", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", nargs="?", type=Path, default=DEFAULT_MAP)
    parser.add_argument("--output", type=Path, default=DEFAULT_HEADER)
    args = parser.parse_args()
    try:
        header = firmware_header(*load_pin_map(args.map))
        args.output.write_text(header, encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Pin map error: {error}\n")


if __name__ == "__main__":
    main()
