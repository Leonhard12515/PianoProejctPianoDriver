"""A single cancellable owner for the piano's buffered USB session."""

import math
import re
import threading
from collections import deque
from uuid import uuid4

from serial.tools import list_ports

from MidiDriver import play_midi
from .simulator import Simulator

MIN_SPEED, MAX_SPEED = .25, 2.
MAX_QUEUE = 200
BUSY = ("preparing", "playing", "seeking", "stopping")
REPEAT_BOOST_PWM = 6  # Extra PWM percentage points available to fit tight repeats on the piano.

BUS_FAULT = re.compile(r"\bERR QFAULT (START|HOLD|RELEASE) port=([1-8]) out=(1[0-5]|[0-9]) "
                       r"addr=(0x[0-9A-Fa-f]{1,2}) wire=([0-9]{1,3})(?=[' ]|$)")
WIRE_REASONS = {1: "The write exceeded the Wire buffer size.",
                2: "The device did not acknowledge its address.",
                3: "The device acknowledged its address but did not acknowledge a data byte.",
                4: "Wire reported an unspecified I²C bus error.",
                5: "The I²C write timed out."}


def decode_bus_fault(message, mapping):
    match = BUS_FAULT.search(message)
    if not match:
        return None
    phase, port_text, output_text, address, wire_text = match.groups()
    port, output, wire = int(port_text), int(output_text), int(wire_text)
    midi = next((note for note, route in mapping.routes.items() if route == (port, output)), None)
    key = midi - 20 if midi is not None else None
    note = None
    target = f"port {port}, output {output}"
    if midi is not None:
        pitch = ("C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B")[midi % 12]
        note = f"{pitch}{midi // 12 - 1}"
        target = f"key {key} ({note}) on {target}"
    action = {"START": "start the strike", "HOLD": "switch to holding power", "RELEASE": "release the key"}[phase]
    chip = {0x40: "PCA9685 PWM controller", 0x70: "I²C multiplexer"}.get(int(address, 16), "I²C device")
    reason = WIRE_REASONS.get(wire, "Wire returned an unrecognized error code.")
    summary = (f"The Mega could not confirm the write to {action} for {target}. "
               f"{chip} at {address}, Wire {wire}. {reason}")
    return dict(summary=summary, raw=match.group(), phase=phase, port=port, output=output,
                address=address, wire=wire, key=key, note=note)


def apply_recorded_strike_floor(mapping):
    note = 82  # Physical key 62, A♯5.
    if (mapping.routes.get(note) == (6, 5) and mapping.min_pwm.get(note) == 67
            and mapping.max_pwm.get(note) == 100 and mapping.pulse_ms == 100 and note not in mapping.timings):
        # At 83% and 86% PWM, the isolated A♯5 test heard 0/4 at 50 ms and 4/4 at 75 ms.
        mapping.strike_floors_ms[note] = 75


def apply_website_strike_settings(mapping, *, automatic):
    apply_recorded_strike_floor(mapping)
    note = 78  # Physical key 58, F♯5.
    if (automatic and mapping.routes.get(note) == (6, 9) and mapping.min_pwm.get(note) == 66
            and mapping.max_pwm.get(note) == 100 and mapping.pulse_ms == 100 and note not in mapping.timings):
        # Four weak attacks in the recording. Give soft notes a little more power
        # and aim for the pin's calibration pulse when the next repeat leaves room.
        mapping.min_pwm[note] = 69
        mapping.preferred_strike_ms[note] = mapping.pulse_ms


def playback_options(data):
    try:
        speed = float(data.get("speed", 1.))
    except (ValueError, TypeError):
        raise ValueError("Enter a playback speed.") from None
    if not MIN_SPEED <= speed <= MAX_SPEED:
        raise ValueError("Playback speed must be between 0.25× and 2×.")
    pedal = data.get("pedal", "full")
    if pedal not in ("full", "adaptive", "off"):
        raise ValueError("Choose a sustain-pedal setting.")
    gap = data.get("keyReturn")
    if gap is not None and (type(gap) is not int or not play_midi.MIN_KEY_RETURN_MS <= gap <= play_midi.MAX_KEY_RETURN_MS):
        raise ValueError(f"Key return time must be {play_midi.MIN_KEY_RETURN_MS}–{play_midi.MAX_KEY_RETURN_MS} ms.")
    return speed, pedal, gap


class Playback:
    def __init__(self, simulate):
        self.simulator = Simulator() if simulate else None
        self.lock = threading.Lock()
        self.thread = None
        self.cancel = threading.Event()
        self.next_position_ms = None
        self.cancelled_requests = deque(maxlen=64)
        self.queue = deque()  # Songs waiting to play on the piano, each with its own settings.
        self.closed = False
        self.halted = False  # Stop also holds the queue that a finishing song would otherwise start.
        self.state = dict(phase="idle", played=0, skipped=0, elapsed=0, duration=0, lastFault=None)

    def ports(self):
        if self.simulator:
            return [dict(id="simulated-mega", name="Simulated Mega")]
        return [dict(id=p.device, name=f"{p.device} · {p.description}") for p in sorted(list_ports.comports())]

    def snapshot(self):
        with self.lock:
            return self.status()

    def status(self):
        # Called under the lock.
        queue = [dict(id=item["id"], title=item["piece"].title, composer=item["piece"].composer,
                      duration=item["piece"].duration, version=item["version"]) for item in self.queue]
        return dict(self.state, queue=queue)

    def busy(self):
        # Called under the lock.
        return bool(self.thread and self.thread.is_alive())

    def prepare(self, piece, path, version, port, settings):
        """Check the settings of one performance before it plays or joins the queue."""
        speed, pedal, gap = playback_options(settings)
        strength = play_midi.validate_strength(settings.get("strength", play_midi.ORIGINAL_STRENGTH))
        min_strike_ms = settings.get("minStrike")
        if min_strike_ms is not None and (type(min_strike_ms) is not int
                                          or not 1 <= min_strike_ms <= play_midi.MAX_PULSE_MS):
            raise ValueError(f"Minimum strike must be a whole number from 1 to {play_midi.MAX_PULSE_MS} ms.")
        slow_for_repeats = settings.get("slowForRepeats", False)
        if type(slow_for_repeats) is not bool:
            raise ValueError("Slow the whole song to fit repeats must be true or false.")
        if port not in [p["id"] for p in self.ports()]:
            raise ValueError("Select an available Arduino port.")
        return dict(id=uuid4().hex, piece=piece, version=version, port=port, strength=strength,
                    args=(path, port, speed, pedal, gap, min_strike_ms, slow_for_repeats, strength))

    def launch(self, item):
        # Called under the lock while the piano is idle.
        piece = item["piece"]
        self.halted = False
        self.cancel = threading.Event()
        self.next_position_ms = None
        self.state = dict(phase="preparing", piece=piece.id, title=piece.title,
                          playbackId=uuid4().hex,
                          version=item["version"], port=item["port"], strength=item["strength"],
                          elapsed=0, duration=0, played=0, skipped=0, lastFault=self.state["lastFault"])
        self.thread = threading.Thread(target=self.run, args=item["args"], daemon=True)
        self.thread.start()

    def start(self, piece, path, version, port, settings):
        item = self.prepare(piece, path, version, port, settings)
        request_id = settings.get("requestId")
        with self.lock:
            if request_id and request_id in self.cancelled_requests:
                return self.status()
            if self.busy():
                raise ValueError("The piano is busy. Stop the current playback first, or add the song to the queue.")
            self.launch(item)
            return self.status()

    def enqueue(self, piece, path, version, port, settings):
        """Add a song to the piano queue. An idle piano with an empty queue starts it at once."""
        item = self.prepare(piece, path, version, port, settings)
        with self.lock:
            if self.closed:
                raise ValueError("The studio is shutting down.")
            if len(self.queue) >= MAX_QUEUE:
                raise ValueError(f"The queue holds up to {MAX_QUEUE} songs.")
            if self.busy() or self.queue:
                self.queue.append(item)
            else:
                self.launch(item)
            return self.status()

    def dequeue(self, item_id):
        with self.lock:
            self.queue = deque(item for item in self.queue if item["id"] != item_id)
            return self.status()

    def clear_queue(self):
        with self.lock:
            self.queue.clear()
            return self.status()

    def play_next(self):
        """Resume the queue after Stop, an error or a skipped song."""
        with self.lock:
            if self.busy():
                raise ValueError("The piano is busy. Stop the current playback first.")
            if not self.queue:
                raise ValueError("The queue is empty.")
            self.launch(self.queue.popleft())
            return self.status()

    def advance(self):
        # A song that finished normally hands the piano to the next one. Stop and errors pause the queue.
        with self.lock:
            if not (self.closed or self.halted) and self.state["phase"] == "done" and self.queue:
                self.launch(self.queue.popleft())

    def run(self, path, port, speed, pedal, gap, min_strike_ms=None, slow_for_repeats=False,
            strength=play_midi.ORIGINAL_STRENGTH):
        mapping = None
        try:
            mapping = play_midi.load_map(play_midi.DEFAULT_MAP)
            apply_website_strike_settings(mapping, automatic=min_strike_ms is None)
            score = play_midi.read_score(path, mapping, mapping.pulse_ms, hold_pedal=pedal != "off",
                                         adaptive_pedal=pedal == "adaptive", key_return_ms=gap,
                                         follow_note_lengths=True, speed=speed, original_tempo=not slow_for_repeats,
                                         min_strike_ms=min_strike_ms, repeat_boost_pwm=REPEAT_BOOST_PWM,
                                         strength=strength)
            duration = max((t + max(play_midi.output_gate(c, mapping.pulse_ms)[1] for c in chord)/1000
                            for t, chord in score), default=0)
            with self.lock:
                self.state.update(duration=duration, skipped=score.omitted)
                if score.tempo_scale > 1:
                    self.state["timingNotice"] = score.tempo_notice()
                elif score.delayed or score.boosted:
                    self.state["timingNotice"] = score.repeat_notice()

            def progress(played, skipped, ms):
                with self.lock:
                    if not self.cancel.is_set():
                        self.state.update(phase="playing", elapsed=min(duration, ms/1000))
                    self.state.update(played=played, skipped=skipped + score.omitted)

            result = play_midi.play(port, score, mapping.pulse_ms, stop_event=self.cancel,
                                    key_return_ms=gap or play_midi.EXPRESSIVE_KEY_RETURN_MS,
                                    buffered=True, require_queue=True, on_progress=progress, take_seek=self.take_seek,
                                    session_factory=self.simulator.session if self.simulator else None)
            with self.lock:
                if result is None or self.state["phase"] == "stopping":
                    self.state.update(phase="stopped")
                else:
                    self.state.update(phase="done", elapsed=duration, played=result.played, skipped=result.skipped)
        except Exception as error:
            message = str(error) or type(error).__name__
            fault = decode_bus_fault(message, mapping) if mapping is not None else None
            with self.lock:
                self.state.update(phase="error", message=message)
                if fault:
                    fault.update(title=self.state.get("title"), elapsed=self.state["elapsed"])
                    self.state.update(fault=fault, lastFault=fault)
        self.advance()

    def seek(self, playback_id, seconds):
        if type(seconds) not in (int, float) or not math.isfinite(seconds):
            raise ValueError("Choose a position in seconds.")
        with self.lock:
            if self.state["phase"] != "playing" or playback_id != self.state.get("playbackId"):
                raise ValueError("Wait until the current piano performance is playing before jumping.")
            seconds = max(0., min(seconds, self.state["duration"]))
            self.next_position_ms = round(seconds * 1000)
            self.state.update(phase="seeking", elapsed=seconds, jumped=True)
            self.cancel.set()
            return self.status()

    def take_seek(self):
        with self.lock:
            position = self.next_position_ms
            if position is not None:
                self.next_position_ms = None
                self.cancel.clear()
            return position

    def stop(self, request_id=None):
        with self.lock:
            if request_id:
                self.cancelled_requests.append(request_id)
            self.halted = True
            if self.state["phase"] in BUSY:
                self.next_position_ms = None
                self.cancel.set()
                self.state["phase"] = "stopping"
            return self.status()

    def close(self):
        with self.lock:
            self.closed = True
            self.queue.clear()
        self.stop()
        if self.thread:
            self.thread.join()
        if self.simulator:
            self.simulator.temp.cleanup()
