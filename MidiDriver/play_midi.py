"""Play a Standard MIDI File through the PianoDriver controller."""

import argparse
import csv
import sys
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count, groupby
from math import inf
from pathlib import Path
from typing import Optional

import serial

if __package__:
    from .drive_map import DEFAULT_RETURN_MS, load_drive_map
    from .key_timing import Timing, load_timing, timing_at
    from .midi_keys import read_key_events
    from .pin_map import DEFAULT_MAP, DEFAULT_PULSE_MS, MAX_PEAK_HOLD_MS, MAX_PULSE_MS, read_pin_map
    from .song_queue import QueuedResult, encode_score, queue_capacity, stream_score
    from .thump_profiles import PROFILE_DIR, load_profiles, mitigate_chord
else:
    from drive_map import DEFAULT_RETURN_MS, load_drive_map
    from key_timing import Timing, load_timing, timing_at
    from midi_keys import read_key_events
    from pin_map import DEFAULT_MAP, DEFAULT_PULSE_MS, MAX_PEAK_HOLD_MS, MAX_PULSE_MS, read_pin_map
    from song_queue import QueuedResult, encode_score, queue_capacity, stream_score
    from thump_profiles import PROFILE_DIR, load_profiles, mitigate_chord


REPLY_TIMEOUT = 1.0
# The AVR serial ring has 63 usable bytes. Leave room for an emergency newline and STOP.
CHORD_WINDOW_BYTES = 63 - len(b"\nSTOP\n")
RAMP_TIMER_MARGIN_MS = 2  # The Uno clears the ramp on its next millisecond timer scan.
RETRIGGER_MS = 5  # Match the off interval used by the Mega envelope engine.
REPEAT_GAP_MS = 15  # Planned key return, including room for serial acknowledgement jitter.
MIN_KEY_RETURN_MS = RETRIGGER_MS
DEFAULT_KEY_RETURN_MS = MIN_KEY_RETURN_MS
EXPRESSIVE_KEY_RETURN_MS = DEFAULT_RETURN_MS
FULL_POWER_STRIKE_MS = 55  # Reported working pulse at 100% duty on this piano.
REPEAT_BOOST_PWM = 5  # Percentage points, bounded by the key's measured maximum.
RELEASE_ALLOWANCE_MS = 3  # An OFF timer scan and its I²C acknowledgement can run a few ms late.
MAX_KEY_RETURN_MS = MAX_PEAK_HOLD_MS
MIN_STRENGTH, ORIGINAL_STRENGTH, MAX_STRENGTH = 50, 100, 200


class NoteMap(dict):
    """MIDI note to serial command prefix and calibrated per-note PWM range."""

    def __init__(self, pulse_ms=DEFAULT_PULSE_MS):
        super().__init__()
        self.pulse_ms = pulse_ms
        self.routes = {}
        self.min_pwm = {}
        self.max_pwm = {}
        self.ramps = {}
        self.timings = {}
        self.estimated_timings = {}
        self.strike_floors_ms = {}
        self.preferred_strike_ms = {}


def load_map(path, *, mitigate_thumps=False):
    if path.suffix.lower() == ".json":
        pins = read_pin_map(path)
        mapping = NoteMap(pins.pulse_ms)
        mapping.timings = load_timing(path, pins)
        mapping.estimated_timings = load_drive_map(path, pins)
        if mitigate_thumps:
            mapping.ramps = load_profiles(PROFILE_DIR, pins)
        for key, pin in pins.routes.items():
            if pin is not None and pin[0] in pins.enabled_ports:
                note = key + 20
                mapping[note] = f"KEY {key}"
                mapping.routes[note] = pin
                if key in pins.min_pwm:
                    mapping.min_pwm[note] = pins.min_pwm[key]
                if key in pins.max_pwm:
                    mapping.max_pwm[note] = pins.max_pwm[key]
        return mapping

    # Explicit CSV files use the original physical HIT protocol.
    mapping = NoteMap()
    outputs = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.reader(handle, strict=True)
        if next(rows, None) != ["note", "port", "output"]:
            raise ValueError(f"{path} needs the header note,port,output")
        for row in rows:
            if not row:
                continue
            try:
                note, port, output = map(int, row)
            except ValueError as error:
                raise ValueError(f"{path} line {rows.line_num} needs three integers") from error
            if not (0 <= note <= 127 and 1 <= port <= 8 and 0 <= output <= 15):
                raise ValueError(f"{path} line {rows.line_num} has an out-of-range value")
            if note in mapping or (port, output) in outputs:
                raise ValueError(f"{path} line {rows.line_num} repeats a note or physical output")
            mapping[note] = f"HIT {port} {output}"
            outputs.add((port, output))
    if not mapping:
        raise ValueError(f"{path} has no mapped keys")
    return mapping


def validate_strength(percent):
    if type(percent) is not int or not MIN_STRENGTH <= percent <= MAX_STRENGTH:
        raise ValueError(f"Song strength must be a whole percentage from {MIN_STRENGTH} to {MAX_STRENGTH}.")
    return percent


def strike_velocity(velocity, strength):
    """Soften an attack, or use its remaining MIDI headroom for a stronger attack."""
    if strength <= ORIGINAL_STRENGTH:
        scaled = velocity * strength
    else:
        scaled = velocity * 100 + (127 - velocity) * (strength - 100)
    return max(1, (scaled + 50) // 100)


def velocity_pwm(velocity, floor=None, ceiling=100):
    """Convert a sounding MIDI note's velocity to the duty of its KEY strike."""
    if type(velocity) is not int or not 1 <= velocity <= 127:
        raise ValueError("MIDI strike velocity must be an integer from 1 to 127")
    if floor is None:
        return max(1, round(velocity * ceiling / 127))
    return round(floor + (velocity - 1) * (ceiling - floor) / 126)


def strike_durations(events, pulse_ms, *, key_return_ms=None, follow_note_lengths=False, measured=()):
    """Fit each pulse to its articulation and leave the key time to return before a repeat."""
    def interval_ms(start, end):
        if follow_note_lengths:
            # The board schedules each absolute timestamp on its millisecond clock.
            return round(end * 1000) - round(start * 1000)
        return round((end - start) * 1000)

    if key_return_ms is None:
        key_return_ms = EXPRESSIVE_KEY_RETURN_MS if follow_note_lengths else DEFAULT_KEY_RETURN_MS
    next_event = {}
    next_strike = {}
    durations = {}
    for event in reversed(events):
        note, when = event.note, event.when
        if event.velocity:
            release = next_event[note]
            gate_ms = interval_ms(when, release)
            if follow_note_lengths:
                # Some files end immediately after their final note-on, with no usable release.
                duration = max(1, gate_ms) if release > when or note in measured else pulse_ms
            elif event.pedaled:
                duration = gate_ms
            elif event.fast and gate_ms > 0:
                duration = min(pulse_ms, gate_ms)
            else:
                duration = pulse_ms
            if note in next_strike and not follow_note_lengths:
                interval = interval_ms(when, next_strike[note])
                gap = max(key_return_ms, min(REPEAT_GAP_MS, interval // 4))
                duration = min(duration, interval - gap)
            duration = max(1, min(duration, MAX_PEAK_HOLD_MS))
            durations[when, note] = max(duration, durations.get((when, note), 0))
            next_strike[note] = when
        next_event[note] = when
    return durations


class TimedScore(list):
    def __init__(self):
        super().__init__()
        self.return_gaps = {}  # (score time, output) -> required off time AFTER this gate.
        self.omitted = 0
        self.delayed = 0
        self.boosted = 0
        self.max_delay_ms = 0
        self.tempo_scale = 1.0  # Multiply requested performance time by this factor.

    def tempo_notice(self):
        return f"Playing at {100 / self.tempo_scale:.1f}% of the requested tempo to fit repeated notes."

    def repeat_notice(self):
        parts = ["Kept the song tempo."]
        if self.delayed:
            noun = "repeat" if self.delayed == 1 else "repeats"
            parts.append(f"Delayed {self.delayed:,} {noun} by up to {self.max_delay_ms} ms.")
        if self.boosted:
            noun = "strike" if self.boosted == 1 else "strikes"
            parts.append(f"Increased strike power on {self.boosted:,} {noun}.")
        return " ".join(parts)


@dataclass
class KeyStrike:
    when: float
    note: int
    duty: int
    timing: Optional[Timing]
    duration: int = 0
    return_ms: int = 0


def minimum_repeat_gap(first, second, override):
    return override or max(first.short_off, second.gap(first.on))


def performance_tempo(attacks, return_ms):
    """Find one tempo that fits all same-key repeats on the Mega's millisecond clock."""
    intervals = []
    for notes in attacks.values():
        for first, second in zip(notes, notes[1:]):
            off = minimum_repeat_gap(first.timing, second.timing, return_ms)
            intervals.append((first.when, second.when, first.timing.on + off + RELEASE_ALLOWANCE_MS))

    def fits(scale):
        return all(round(end * scale * 1000) - round(start * scale * 1000) >= required
                   for start, end, required in intervals)

    if fits(1.0):
        return 1.0
    scale = max(1.0, max(required / ((end - start) * 1000) for start, end, required in intervals))
    if fits(scale):
        return scale
    # Independently rounded onsets at half-millisecond boundaries can lose a tick.
    return max((required + 1) / ((end - start) * 1000) for start, end, required in intervals)


def repeat_strength(strike, prior, following, override, candidates):
    """Choose a small power increase only when a same-key repeat is physically tight."""
    written = round(strike.when * 1000)
    next_written = round(following.when * 1000) if following else None

    def lateness(timing):
        start = written
        if prior:
            ready = (round(prior.when * 1000) + prior.timing.on
                     + minimum_repeat_gap(prior.timing, timing, override) + RELEASE_ALLOWANCE_MS)
            start = max(start, ready)
        next_late = 0
        if following:
            next_ready = (start + timing.on + minimum_repeat_gap(timing, following.timing, override)
                          + RELEASE_ALLOWANCE_MS)
            next_late = max(0, next_ready - next_written)
        return start - written, next_late

    late, next_late = lateness(strike.timing)
    if not (late or next_late):
        return strike.duty, strike.timing

    # Protect the current beat first, then the next one. For a rescue choose a shorter
    # gate; for an upcoming repeat use the smallest audible change that frees the key.
    def rank(duty, timing, delays):
        return (*delays, timing.on if late else 0, -duty if late else duty)

    best = strike.duty, strike.timing
    best_rank = rank(*best, (late, next_late))
    for duty, timing in candidates(strike.note, strike.duty):
        if timing.on <= strike.timing.on:
            candidate_rank = rank(duty, timing, lateness(timing))
            if candidate_rank < best_rank:
                best, best_rank = (duty, timing), candidate_rank
    return best


def place_repeat(prior, strike, next_strike, override, song_end_ms, score):
    """Return the short-strike gap for this pair, or None if this repeat misses its slot."""
    when = round(strike.when * 1000)
    released = round(prior.when * 1000) + prior.timing.on + RELEASE_ALLOWANCE_MS
    gap = minimum_repeat_gap(prior.timing, strike.timing, override)
    due = released + gap
    if due > when:
        # Yield to the next written attack on this key. The last gate must still fit in the piece.
        if (song_end_ms is None or due + strike.timing.on > song_end_ms
                or (next_strike and due >= round(next_strike.when * 1000))):
            return None
        delay = due - when
        strike.when = due / 1000
        strike.duration -= delay  # Keep the written release if the new minimum fits.
        score.delayed += 1
        score.max_delay_ms = max(score.max_delay_ms, delay)
    return gap


def fit_repeats(strikes, override, score, *, song_end_ms=None, boost=None):
    """Plan one physical output. A missed deadline never shifts the other keys."""
    prior = None
    for index, strike in enumerate(strikes):
        following = strikes[index + 1] if index + 1 < len(strikes) else None
        original_duty = strike.duty
        if song_end_ms is not None and boost is not None:
            strike.duty, strike.timing = repeat_strength(strike, prior, following, override, boost)
        if prior is not None:
            gap = place_repeat(prior, strike, following, override, song_end_ms, score)
            if gap is None:
                strike.duration = 0
                score.omitted += 1
                continue
            budget = round(strike.when * 1000) - round(prior.when * 1000) - RELEASE_ALLOWANCE_MS
            held_gap = override or max(gap, prior.timing.held_off, strike.timing.held_off)
            prior.duration = max(prior.timing.on, min(prior.duration, budget - held_gap))
            prior.return_ms = gap if prior.duration == prior.timing.on else held_gap
        score.boosted += int(strike.duty > original_duty)
        strike.duration = max(strike.timing.on, strike.duration)
        strike.return_ms = override or strike.timing.gap(strike.duration)
        prior = strike


def read_score(path, mapping, pulse_ms, *, hold_pedal=True, adaptive_pedal=None,
               key_return_ms=None, follow_note_lengths=False, speed=1.0, original_tempo=True,
               min_strike_ms=None, local_repeats=True, repeat_boost_pwm=REPEAT_BOOST_PWM,
               strength=ORIGINAL_STRENGTH):
    """Build timed strikes from MIDI. Expressive strikes normally follow the song clock per key."""
    validate_strength(strength)
    if min_strike_ms is not None:
        if type(min_strike_ms) is not int or not 1 <= min_strike_ms <= MAX_PULSE_MS:
            raise ValueError(f"Minimum strike must be a whole number from 1 to {MAX_PULSE_MS} ms")
        if not follow_note_lengths:
            raise ValueError("Minimum strike applies to expressive MIDI playback")
    if adaptive_pedal is None:
        adaptive_pedal = not follow_note_lengths
    skipped = defaultdict(int)
    events = read_key_events(path, mapping, hold_pedal=hold_pedal, adaptive_pedal=adaptive_pedal,
                             speed=speed, skipped=skipped)
    profiles = getattr(mapping, "timings", {})
    estimates = getattr(mapping, "estimated_timings", {})
    strike_floors = getattr(mapping, "strike_floors_ms", {})
    floors = getattr(mapping, "min_pwm", {})
    ceilings = getattr(mapping, "max_pwm", {})
    calibration_ms = getattr(mapping, "pulse_ms", pulse_ms)

    def strike_timing(note, duty):
        if note in profiles:
            return timing_at(profiles[note], duty)
        estimate = estimates.get(note, {}).get(duty)
        if estimate is not None and min_strike_ms is None:
            on = estimate.on
        else:
            on = min_strike_ms or (calibration_ms if note in floors else 1)
            if duty == 100:
                on = min(on, FULL_POWER_STRIKE_MS, calibration_ms)
        if note in strike_floors:
            # The full-power shortcut is a fallback. A tested pin keeps its floor,
            # and a longer requested minimum still applies at full power.
            on = max(on, strike_floors[note], min_strike_ms or 0)
        if estimate is not None:
            return Timing(on, estimate.gap(on), estimate.held_off)
        return Timing(on, EXPRESSIVE_KEY_RETURN_MS, EXPRESSIVE_KEY_RETURN_MS)

    def repeat_boost(note, duty):
        limit = min(duty + repeat_boost_pwm, ceilings.get(note, duty))
        for louder in range(duty + 1, limit + 1):
            yield louder, strike_timing(note, louder)

    score = TimedScore()
    by_key = defaultdict(list)
    strikes = []
    for event in events:
        if event.velocity:
            note = event.note
            velocity = strike_velocity(event.velocity, strength)
            duty = velocity_pwm(velocity, floors.get(note), ceilings.get(note, 100))
            timing = strike_timing(note, duty) if follow_note_lengths else None
            strike = KeyStrike(event.when, note, duty, timing)
            strikes.append(strike)
            by_key[note].append(strike)
    if follow_note_lengths and not original_tempo:
        score.tempo_scale = performance_tempo(by_key, key_return_ms)
    if score.tempo_scale > 1:
        for event in events:  # Scale the recorded releases and pedal lifts along with the attacks.
            event.when *= score.tempo_scale
        for strike in strikes:
            strike.when *= score.tempo_scale
    durations = strike_durations(events, pulse_ms, key_return_ms=key_return_ms,
                                 follow_note_lengths=follow_note_lengths, measured=profiles.keys() | floors.keys())
    preferred = getattr(mapping, "preferred_strike_ms", {})
    piece_end_ms = round(events.end_time * score.tempo_scale * 1000)
    for strike in strikes:
        strike.duration = durations[strike.when, strike.note]
        if follow_note_lengths and min_strike_ms is None and strike.note in preferred:
            # A longer requested gate can yield to the next repeat in fit_repeats.
            room = piece_end_ms - round(strike.when * 1000)
            strike.duration = max(strike.duration, min(preferred[strike.note], room))
    if follow_note_lengths:
        end_ms = round(events.end_time * 1000) if local_repeats and original_tempo else None
        for notes in by_key.values():
            fit_repeats(notes, key_return_ms, score, song_end_ms=end_ms, boost=repeat_boost)
    # A repeated key may now fall after a different key that originally followed it.
    chords = defaultdict(list)
    for strike in sorted(strikes, key=lambda s: s.when):
        if strike.duration:
            prefix = mapping[strike.note]
            chords[strike.when].append(f"{prefix} {strike.duration} {strike.duty}")
            if strike.return_ms:
                score.return_gaps[strike.when, tuple(prefix.split()[1:])] = strike.return_ms
    score.extend(chords.items())
    if score.omitted:
        print(f"Timing limits omit {score.omitted} repeat(s) on the score clock.", file=sys.stderr)
    score.omitted += sum(skipped.values())
    return score


class Uno:
    """Send complete lines and match replies in order while the score clock runs."""

    def __init__(self, device, on_ack=None, reply_timeout=REPLY_TIMEOUT):
        self.device = device
        self.on_ack = on_ack
        self.reply_timeout = reply_timeout
        self.pending = deque()
        self.received = bytearray()
        self.last_strike = {}  # Output -> (acknowledged command, host write time).

    def send(self, commands, *, stop_event=None, score_time=None, replies=None):
        outstanding = sum(len(item[0]) + 1 for item in self.pending)
        batch = []
        for command in commands:
            size = len(command) + 1  # ASCII plus newline.
            if outstanding + size > CHORD_WINDOW_BYTES:
                if batch:
                    self._write_lines(batch, score_time, replies)
                    batch = []
                # Each complete reply frees that line's bytes in the AVR RX ring.
                # Refill the window while later lines are still in flight.
                while self.pending and outstanding + size > CHORD_WINDOW_BYTES:
                    if not self.wait(stop_event=stop_event, wake_on_reply=True):
                        return False
                    outstanding = sum(len(item[0]) + 1 for item in self.pending)
            if stop_event is not None and stop_event.is_set():
                return False
            # A long Mega DEF is a single line and gets the link to itself.
            batch.append(command)
            outstanding += size
        if batch:
            self._write_lines(batch, score_time, replies)
        return True

    def _write_lines(self, commands, score_time=None, replies=None):
        data = ("\n".join(commands) + "\n").encode("ascii")
        if self.device.write(data) != len(data):
            raise OSError("Incomplete serial write")
        expires = time.monotonic() + self.reply_timeout
        self.pending.extend((line, expires, score_time, replies) for line in commands)

    def exchange(self, commands, *, stop_event=None):
        """Return raw replies in command order, or None if cancelled."""
        replies = []
        if self.send(commands, stop_event=stop_event, replies=replies) and self.wait(stop_event=stop_event):
            return replies
        return None

    def enable_diagnostics(self):
        self.send(["DIAG"])
        self.wait()

    def check_replies(self):
        available = self.device.in_waiting
        if available:
            self.received.extend(self.device.read(available))
        while b"\n" in self.received:
            line, _, self.received = self.received.partition(b"\n")
            reply = bytes(line).removesuffix(b"\r")
            if not self.pending:
                raise OSError(f"Unexpected serial reply {reply!r}")
            command, expires, score_time, replies = self.pending.popleft()
            if replies is not None:
                # Keep each reply with its request even if a stop interrupts the exchange.
                replies.append(reply)
                continue
            if command == "DIAG" and reply in (b"OK", b"ERR"):
                # Older sketches reject this optional, non-actuating request.
                continue
            sent_at = expires - self.reply_timeout
            if score_time is not None:
                key, _ = output_gate(command, 0)
            if reply != b"OK":
                reason = ("ERR (firmware supplied no reason)" if reply == b"ERR"
                          else reply.decode("ascii", errors="backslashreplace"))
                fields = reply.split()
                i2c_write = fields[:2] == [b"ERR", b"I2C_WRITE"]
                if i2c_write and b"wire=4" in fields:
                    detail = f"Arduino reported an unspecified I²C bus error ({reason}) for {command}"
                else:
                    detail = f"PianoDriver returned {reason} for {command}"
                if score_time is not None:
                    detail += f" at score {score_time:.3f} s"
                    if not i2c_write and key in self.last_strike:
                        previous, previous_write = self.last_strike[key]
                        gap = (sent_at - previous_write) * 1000
                        detail += f". Previous accepted {previous} was sent {gap:.1f} ms earlier"
                raise OSError(detail)
            if score_time is not None:
                self.last_strike[key] = (command, sent_at)
            if self.on_ack is not None:
                self.on_ack(command)
        if self.pending and time.monotonic() >= self.pending[0][1]:
            raise OSError(f"Timed out waiting for a reply to {self.pending[0][0]}")

    def wait(self, until=None, *, stop_event=None, wake_on_reply=False):
        """Service replies until the deadline, or wake early to reschedule acknowledged keys."""
        while True:
            if stop_event is not None and stop_event.is_set():
                return False
            outstanding = len(self.pending)
            self.check_replies()
            if wake_on_reply and len(self.pending) < outstanding:
                return True
            if until is None and not self.pending:
                return True
            deadline = until if until is not None else self.pending[0][1]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if until is not None:
                    return True
                continue
            delay = min(remaining, 0.002) if self.pending else remaining
            if stop_event is None:
                time.sleep(delay)
            else:
                stop_event.wait(delay)


@contextmanager
def uno_session(port, *, on_ack=None, baud=115200, reset_seconds=2, reply_timeout=REPLY_TIMEOUT):
    with serial.Serial(port, baud, timeout=0, write_timeout=reply_timeout, exclusive=True) as device:
        if sys.platform.startswith("linux"):
            # Uploaders and serial monitors can open a tty without honoring pyserial's flock.
            import fcntl
            import termios
            fcntl.ioctl(device.fileno(), termios.TIOCEXCL)
        uno = Uno(device, on_ack, reply_timeout)
        try:
            time.sleep(reset_seconds)  # Opening USB serial can reset an Uno into its bootloader.
            device.reset_input_buffer()
            uno.send(["STOP"])
            uno.wait()
            yield uno
            # Stop immediately, even if cancellation left a batch awaiting replies.
            uno._write_lines(["STOP"])
            uno.wait()
        except BaseException:
            try:
                # Terminate a possible partial line before the emergency STOP.
                device.write(b"\nSTOP\n")
                device.flush()
            except OSError as error:
                print(f"Could not send STOP: {error}", file=sys.stderr)
            raise


def preview_chords(score, profiles, pulse_ms):
    free_at = 0.0
    for when, chord in score:
        if profiles and when >= free_at:
            chord, rise = mitigate_chord(chord, profiles, pulse_ms)
            if rise:
                free_at = when + (rise + RAMP_TIMER_MARGIN_MS) / 1000
        yield when, chord


def output_gate(command, pulse_ms):
    fields = command.split()
    if fields[0] == "HIT":
        return tuple(fields[1:3]), int(fields[3])
    if fields[0] in ("KEY", "RAMP") and len(fields) >= 4:
        return (fields[1],), int(fields[2])
    return tuple(fields[1:2]), pulse_ms  # Bench commands supply their total duration to play().


def due_chords(score, pulse_ms, uno, release_at, stop_event, *, key_return_ms=DEFAULT_KEY_RETURN_MS,
               return_gaps=None):
    """Keep a FIFO per output so only its own repeats wait for a late strike."""
    queues = defaultdict(deque)
    positions = count()
    previous_gaps = {}
    for when, chord in score:
        for command in chord:
            key, _ = output_gate(command, pulse_ms)
            queues[key].append((when, next(positions), command))
    start = time.monotonic()
    while queues:
        heads = []
        for key, queue in queues.items():
            when, position, command = queue[0]
            ready = start + when
            if key not in previous_gaps:
                ready = max(ready, release_at.get(key, -inf) + key_return_ms / 1000)
            heads.append((ready, when, position, key, command))
        earliest = min(heads)[0]
        if not uno.wait(None if earliest == inf else earliest, stop_event=stop_event, wake_on_reply=True):
            return
        now = time.monotonic()
        due = sorted((when, pos, key, cmd) for ready, when, pos, key, cmd in heads if ready <= now)
        for when, group in groupby(due, key=lambda entry: entry[0]):
            chord = []
            for _, _, key, command in group:
                queues[key].popleft()
                if not queues[key]:
                    del queues[key]
                if key in previous_gaps and release_at.get(key, -inf) + previous_gaps[key] / 1000 > now:
                    print(f"Skipping {command} at {when:.3f} s: key still returning.", file=sys.stderr)
                    continue
                chord.append(command)
                if return_gaps and (when, key) in return_gaps:
                    previous_gaps[key] = return_gaps[when, key]
                release_at[key] = inf  # The acknowledgement supplies the physical timer's upper bound.
            if chord:
                yield when, chord


def play(port, score, pulse_ms, *, on_ack=None, stop_event=None, profiles=None,
         key_return_ms=DEFAULT_KEY_RETURN_MS, buffered=False, require_queue=False,
         on_progress=None, session_factory=None, take_seek=None):
    if stop_event is not None and stop_event.is_set():
        return
    events = None
    return_gaps = getattr(score, "return_gaps", {})
    omitted = getattr(score, "omitted", 0)
    if buffered and not profiles and on_ack is None:
        # Older boards need the original commands after the capability check.
        score = list(score)
        events = encode_score(score)
        if stop_event is not None and stop_event.is_set():
            return
    release_at = {}

    def acknowledged(command):
        if command != "STOP":
            key, duration = output_gate(command, pulse_ms)
            release_at[key] = time.monotonic() + duration / 1000
        if on_ack is not None:
            on_ack(command)

    with (session_factory or uno_session)(port, on_ack=acknowledged) as uno:
        if events is not None:
            capacity = queue_capacity(uno, stop_event)
            if capacity is None:
                return
            if capacity:
                guard = min(key_return_ms, min(return_gaps.values(), default=key_return_ms))
                result = stream_score(uno, events, capacity, guard, stop_event, on_progress=on_progress,
                                      take_seek=take_seek, seek_return_ms=max(return_gaps.values(), default=key_return_ms))
                if result is not None and omitted:
                    return QueuedResult(result.played, result.skipped + omitted, result.unsent_skipped + omitted)
                return result
            if require_queue:
                raise OSError("This firmware does not advertise the Mega song queue. Load the buffered Mega sketch.")
            print("Arduino firmware uses live serial playback. Update the Mega sketch to enable song buffering.",
                  file=sys.stderr)
        if require_queue:
            raise ValueError("This playback session requires a buffered KEY or HIT score.")
        uno.enable_diagnostics()
        free_at = 0.0
        for when, chord in due_chords(score, pulse_ms, uno, release_at, stop_event,
                                     key_return_ms=key_return_ms, return_gaps=return_gaps):
            rise = 0
            if profiles and time.monotonic() >= free_at:
                chord, rise = mitigate_chord(chord, profiles, pulse_ms)
            if not uno.send(chord, stop_event=stop_event, score_time=when):
                return
            if rise:
                # Anchor the reservation to receipt by the Uno, including any serial backlog.
                if not uno.wait(stop_event=stop_event):
                    return
                free_at = time.monotonic() + (rise + RAMP_TIMER_MARGIN_MS) / 1000
        if uno.wait(stop_event=stop_event) and release_at:
            # A bass key can keep ringing well after the final treble strike finishes.
            uno.wait(max(release_at.values()), stop_event=stop_event)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("midi", type=Path, help="MIDI file to play")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", help="Arduino serial device, e.g. /dev/ttyACM0 or COM3")
    target.add_argument("--dry-run", action="store_true", help="print timed commands without hardware")
    target.add_argument("--diagnose-timing", action="store_true",
                        help="summarize timed strike traffic and repeated-key spacing offline")
    repeats = parser.add_mutually_exclusive_group()
    repeats.add_argument("--original-tempo", action="store_true",
                         help="keep every onset exactly on time, skipping repeats that cannot fit")
    repeats.add_argument("--slow-for-repeats", action="store_true",
                         help="slow the whole song to fit every repeat (default adjusts individual keys)")
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP,
                        help="numbered-key JSON used to build the sketch, or a legacy note,port,output CSV")
    parser.add_argument("--pulse-ms", type=int,
                        help=f"use timed strikes outside pedal passages, 1–{MAX_PEAK_HOLD_MS} ms "
                             "(default follows MIDI note lengths)")
    parser.add_argument("--min-strike-ms", type=int,
                        help=f"try a minimum expressive strike of 1–{MAX_PULSE_MS} ms on keys without measured timing")
    parser.add_argument("--key-return-ms", type=int,
                        help=f"override per-key return times (fallback without timing data: "
                             f"{EXPRESSIVE_KEY_RETURN_MS} ms in ordinary MIDI, {DEFAULT_KEY_RETURN_MS} ms with fixed pulses)")
    pedal = parser.add_mutually_exclusive_group()
    pedal.add_argument("--full-pedal", dest="shorten_pedal", action="store_false",
                       help="follow the full MIDI sustain in fast runs (default)")
    pedal.add_argument("--shorten-pedal", dest="shorten_pedal", action="store_true",
                       help="shorten sustain in fast runs")
    pedal.add_argument("--ignore-pedal", action="store_true", help="ignore MIDI sustain (CC64) during playback")
    parser.set_defaults(shorten_pedal=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--mitigate-thumps", action="store_true", help="use per-key trained ramp profiles")
    modes.add_argument("--envelopes", type=Path, metavar="JSON", help="play gated Mega envelopes from this library")
    args = parser.parse_args()
    if args.envelopes and (args.diagnose_timing or args.key_return_ms is not None):
        parser.error("--diagnose-timing and --key-return-ms apply to timed strikes. "
                     "Use --dry-run for envelope command timing.")
    if args.envelopes and (args.pulse_ms is not None or args.map.suffix.lower() != ".json"):
        parser.error("--envelopes uses MIDI note-offs and a numbered JSON pin map")
    if args.pulse_ms is not None and not 1 <= args.pulse_ms <= MAX_PEAK_HOLD_MS:
        parser.error(f"--pulse-ms must be between 1 and {MAX_PEAK_HOLD_MS}")
    follow_note_lengths = args.pulse_ms is None and not args.mitigate_thumps
    if args.min_strike_ms is not None and (not follow_note_lengths or args.envelopes):
        parser.error("--min-strike-ms applies to ordinary expressive MIDI playback")
    key_return_ms = args.key_return_ms
    if key_return_ms is None:
        key_return_ms = EXPRESSIVE_KEY_RETURN_MS if follow_note_lengths else DEFAULT_KEY_RETURN_MS
    if not MIN_KEY_RETURN_MS <= key_return_ms <= MAX_KEY_RETURN_MS:
        parser.error(f"--key-return-ms must be between {MIN_KEY_RETURN_MS} and {MAX_KEY_RETURN_MS}")
    try:
        mapping = load_map(args.map, mitigate_thumps=args.mitigate_thumps)
        if args.envelopes:
            if __package__:
                from .envelopes import Library
                from .envelope_playback import play_envelopes
            else:
                from envelopes import Library
                from envelope_playback import play_envelopes
            play_envelopes(args.port, args.midi, mapping, Library.load(args.envelopes), args.dry_run,
                           hold_pedal=not args.ignore_pedal, adaptive_pedal=args.shorten_pedal)
            return
        pulse_ms = args.pulse_ms if args.pulse_ms is not None else mapping.pulse_ms
        profiles = mapping.ramps if pulse_ms == mapping.pulse_ms else {}
        if args.mitigate_thumps:
            usable = sum(any(anchors.values()) for anchors in profiles.values())
            print(f"Thump reduction available for {usable} {'key' if usable == 1 else 'keys'} at {pulse_ms} ms.",
                  file=sys.stderr)
        if (mapping.min_pwm or mapping.max_pwm) and pulse_ms != mapping.pulse_ms:
            print(f"Using {pulse_ms} ms strikes with PWM limits measured at {mapping.pulse_ms} ms.", file=sys.stderr)
        score = read_score(args.midi, mapping, pulse_ms, hold_pedal=not args.ignore_pedal,
                           adaptive_pedal=args.shorten_pedal, key_return_ms=args.key_return_ms,
                           follow_note_lengths=follow_note_lengths, original_tempo=not args.slow_for_repeats,
                           local_repeats=not args.original_tempo, min_strike_ms=args.min_strike_ms)
        if score.tempo_scale > 1:
            print(score.tempo_notice(), file=sys.stderr)
        elif score.delayed or score.boosted:
            print(score.repeat_notice(), file=sys.stderr)
        if args.diagnose_timing:
            if __package__:
                from .timing_report import timing_report
            else:
                from timing_report import timing_report
            print(timing_report(preview_chords(score, profiles, pulse_ms), pulse_ms, key_return_ms, score.return_gaps))
        elif args.dry_run:
            for when, chord in preview_chords(score, profiles, pulse_ms):
                for command in chord:
                    print(f"{when:9.3f}s  {command}")
        else:
            result = play(args.port, score, pulse_ms, profiles=profiles, key_return_ms=key_return_ms,
                          buffered=not args.mitigate_thumps)
            if result is not None:
                print(f"Arduino playback finished. Played {result.played} strikes, skipped {result.skipped}.")
    except (OSError, EOFError, ValueError, csv.Error) as error:
        parser.exit(1, f"Playback error: {error or 'incomplete input file'}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Playback interrupted.\n")


if __name__ == "__main__":
    main()
