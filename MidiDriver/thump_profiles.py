"""Select measured clean strikes and apply compatible per-key ramps to MIDI chords."""

import json
import math
import os
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import median


PROFILE_DIR = Path(__file__).with_name("thump_profiles")


def impact_ratio(controls, takes, directory):
    """Compare recorded amplitudes only if another labelled thump reproduces the template."""
    if __package__:
        from .thump_pattern import make_template, match, read_wav
    else:
        from thump_pattern import make_template, match, read_wav
    thumps = [r for r in controls if r["listener_result"] == "thump"]
    if len(thumps) < 2 or not all(r.get("wav") for r in thumps + takes):
        return None
    first = thumps[0]
    samples, rate = read_wav(directory / first["wav"])
    try:
        template = make_template(samples, rate, int(first["command_sample"]))
    except ValueError:
        return None

    def scores(rows):
        result = []
        for row in rows:
            samples, sample_rate = read_wav(directory / row["wav"])
            if sample_rate != rate:
                return []
            _, strength, similarity = match(samples, rate, int(row["command_sample"]), template)
            result.append((strength, similarity))
        return result

    checks = scores(thumps[1:])
    ramps = scores(takes)
    if not checks or not ramps or median(c for _, c in checks) < 0.75:
        return None
    baseline = median([1.0] + [s for s, _ in checks])
    return round(median(s for s, _ in ramps) / baseline, 4)


def choose_ramp(rows, repeats, max_note_loss_db, directory=None):
    """Compare a repeated clean ramp with flat strikes at its peak in the same session."""
    groups = defaultdict(list)
    for row in rows:
        if row["phase"] == "sweep":
            shape = tuple(int(row[k]) for k in ("start_pwm_percent", "peak_pwm_percent", "rise_ms"))
            groups[shape].append(row)

    def levels(takes):
        return [float(r["note_level_db"]) for r in takes if r["note_level_db"] and math.isfinite(float(r["note_level_db"]))]

    reference = next((r for r in reversed(rows) if r["phase"] == "reference" and r["reference_note_level_db"]), None)
    if reference is None:
        return None
    duty = int(reference["reference_pwm_percent"])
    ordinary = groups.get((duty, duty, 0), [])
    if len({r["repeat"] for r in ordinary}) < repeats or not any(r["listener_result"] == "thump" for r in ordinary):
        return None
    ordinary_levels = levels([reference] + [r for r in ordinary if r["listener_result"] in ("clean", "thump")])
    if not ordinary_levels:
        return None
    ref = median(ordinary_levels)
    choices = []
    for (start, peak, rise), takes in groups.items():
        if not rise or start >= peak or len({r["repeat"] for r in takes}) < repeats:
            continue
        if any(r["listener_result"] != "clean" for r in takes):
            continue
        notes = levels(takes)
        controls = groups.get((peak, peak, 0), [])
        control_notes = levels([r for r in controls if r["listener_result"] in ("clean", "thump")])
        if (len(notes) != len(takes) or len({r["repeat"] for r in controls}) < repeats or not control_notes
                or not any(r["listener_result"] == "thump" for r in controls)):
            continue
        # Compare against the ordinary KEY reference as well as the flat matched-peak control.
        level = median(notes)
        if not math.isfinite(ref) or level < ref - max_note_loss_db:
            continue
        ratio = impact_ratio(controls, takes, directory) if directory is not None else None
        if ratio is not None and ratio >= 1:
            continue
        choices.append(dict(start=start, peak=peak, rise_ms=rise, clean_takes=len(takes), impact_ratio=ratio,
                            median_note_db=round(level, 3), reference_note_db=round(ref, 3),
                            flat_thumps=sum(r["listener_result"] == "thump" for r in controls),
                            flat_takes=len(controls), flat_note_db=round(median(control_notes), 3)))
    if not choices:
        return None
    loudest = max(choices, key=lambda c: (c["median_note_db"], -c["peak"]))
    comparable = [c for c in choices if c["median_note_db"] >= loudest["median_note_db"] - max_note_loss_db
                  and c["impact_ratio"] is not None]
    return min(comparable, key=lambda c: (c["impact_ratio"], -c["median_note_db"]), default=loudest)


def save_profile(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(data, out, indent=2, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def load_profiles(directory, pins):
    profiles = defaultdict(dict)
    for path in sorted(directory.glob("key*_v*.json")):
        try:
            p = json.loads(path.read_text(encoding="utf8"))
            key, duty, floor, duration = (p[name] for name in ("key", "playback_pwm", "floor", "strike_ms"))
            if (p["version"] != 1 or not all(type(n) is int for n in (key, duty, floor, duration))
                    or key not in pins.routes or not 1 <= floor <= duty <= 100):
                raise ValueError("invalid key, version, floor, playback duty or duration")
            route = pins.routes[key]
            if (not route or route[0] not in pins.enabled_ports or list(route) != p["route"]
                    or pins.min_pwm.get(key) != p["floor"] or duration != pins.pulse_ms):
                continue
            shape = p["ramp"]
            if shape is not None:
                start, peak, rise = (shape[k] for k in ("start", "peak", "rise_ms"))
                if (not all(type(n) is int for n in (start, peak, rise)) or
                        not 1 <= start < peak <= 100 or not 0 < rise < duration):
                    raise ValueError("invalid ramp")
                shape = (start, peak, rise) if peak <= pins.max_pwm.get(key, 100) else None
            anchors = profiles[key]
            # Adjacent MIDI velocities can round to the same flat duty.
            anchors[duty] = shape if anchors.get(duty, shape) == shape else None
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Invalid thump profile {path}: {error}") from error
    return dict(profiles)


def shape_at(anchors, duty):
    if duty in anchors:
        return anchors[duty]
    lower = max((n for n in anchors if n < duty), default=None)
    upper = min((n for n in anchors if n > duty), default=None)
    if lower is None or upper is None or anchors[lower] is None or anchors[upper] is None:
        return None
    fraction = (duty - lower) / (upper - lower)
    shape = tuple(round(a + fraction * (b - a)) for a, b in zip(anchors[lower], anchors[upper]))
    return shape if shape[0] < shape[1] else None


def mitigate_chord(commands, profiles, calibrated_ms):
    """Use the Uno's single ramp slot for the strongest eligible onset in this chord."""
    best = None
    for i, command in enumerate(commands):
        fields = command.split()
        if len(fields) == 4 and fields[0] == "KEY":
            key, duration, duty = map(int, fields[1:])
            if duration == calibrated_ms and key in profiles:
                shape = shape_at(profiles[key], duty)
                if shape and (best is None or duty > best[0]):
                    best = duty, i, key, shape
    if best is None:
        return commands, 0
    _, index, key, (start, peak, rise) = best
    commands = list(commands)
    commands[index] = f"RAMP {key} {calibrated_ms} {start} {peak} {rise}"
    return commands, rise
