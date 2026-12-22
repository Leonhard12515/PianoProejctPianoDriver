"""Resolve MIDI notes and channel sustain pedals onto physical piano keys."""

import sys
from collections import defaultdict, deque
from dataclasses import dataclass

import mido


CHORD_SPREAD = 0.025  # Group slightly rolled chords into one attack.
FAST_STEP = 0.125     # Sixteenth notes at 120 BPM.


@dataclass
class KeyEvent:
    when: float
    note: int
    velocity: int  # Zero releases the key.
    pedaled: bool = False  # The sounding note overlapped a sustain pedal.
    fast: bool = False


class KeyEvents(list):
    """Resolved key events and the MIDI end time, including any final rest."""

    end_time: float


def record_attack(groups, onset):
    """Mark runs of three fast attacks and return the middle group's start when a group begins."""
    if groups:
        step = onset.when - groups[-1][0].when
        if step < CHORD_SPREAD:
            onset.fast |= groups[-1][0].fast
            groups[-1].append(onset)
            return None
        if step > FAST_STEP:
            groups.clear()
    groups.append([onset])
    if len(groups) == 3:
        for group in groups:
            for note in group:
                note.fast = True
        return groups[1][0].when


def read_key_events(path, mapping, *, hold_pedal=True, adaptive_pedal=True, speed=1.0, skipped=None):
    midi = mido.MidiFile(path)
    if midi.type not in (0, 1) or midi.ticks_per_beat <= 0:
        raise ValueError("Playback requires a type 0 or 1 MIDI file with ticks per beat")

    events = KeyEvents()
    unmapped = set()
    pressed = defaultdict(deque)  # FIFO note-on generations for each channel and pitch.
    pedal_down = set()
    deferred = defaultdict(list)
    attacks = defaultdict(lambda: deque(maxlen=3))  # Per MIDI channel.
    owner = {}
    voices = {}  # Doubled notes at the same onset share one physical strike.

    def release(onset, when):
        note = onset.note
        if owner.get(note) is onset:
            voices[note] -= 1
            if voices[note] == 0:
                del owner[note]
                events.append(KeyEvent(when, note, 0))

    elapsed = 0.0
    for msg in midi:  # Mido merges tracks and applies the tempo map.
        elapsed += msg.time / speed
        if hold_pedal and msg.type == "control_change" and msg.control in (64, 121):
            channel = msg.channel
            if msg.control == 64 and msg.value >= 64:
                if channel not in pedal_down:
                    pedal_down.add(channel)
                    for (ch, note), queue in pressed.items():
                        if ch == channel and owner.get(note) is queue[-1]:
                            queue[-1].pedaled = True
            else:
                pedal_down.discard(channel)
                for onset in deferred.pop(channel, ()):
                    release(onset, elapsed)
            continue
        if msg.type not in ("note_on", "note_off"):
            continue
        sounding = msg.type == "note_on" and msg.velocity > 0
        if msg.note not in mapping:
            if sounding:
                unmapped.add(msg.note)
                if skipped is not None:
                    skipped[msg.note] += 1
            continue
        channel_note = msg.channel, msg.note
        if sounding:
            onset = owner.get(msg.note)
            if onset is None or onset.when != elapsed:
                onset = KeyEvent(elapsed, msg.note, msg.velocity)
                events.append(onset)
                owner[msg.note] = onset
                voices[msg.note] = 0
            onset.velocity = max(onset.velocity, msg.velocity)
            onset.pedaled |= msg.channel in pedal_down
            voices[msg.note] += 1
            pressed[channel_note].append(onset)
            cutoff = record_attack(attacks[msg.channel], onset)
            if adaptive_pedal and cutoff is not None and msg.channel in deferred:
                keep = []
                for tail in deferred[msg.channel]:
                    if tail.fast and tail.when < cutoff:
                        release(tail, elapsed)
                    else:
                        keep.append(tail)
                deferred[msg.channel] = keep
        elif channel_note in pressed:
            queue = pressed[channel_note]
            onset = queue.popleft()
            if not queue:
                del pressed[channel_note]
            groups = attacks[msg.channel]
            tail_expired = (adaptive_pedal and onset.fast and len(groups) == 3
                            and onset.when < groups[1][0].when and elapsed - groups[-1][0].when <= FAST_STEP)
            if msg.channel in pedal_down and not tail_expired:
                deferred[msg.channel].append(onset)
            else:
                release(onset, elapsed)

    if unmapped:
        print("Skipped unmapped MIDI notes:", *sorted(unmapped), file=sys.stderr)
    if not events:
        raise ValueError("No mapped note-on events to play. Check the note map for this file.")
    events.extend(KeyEvent(elapsed, note, 0) for note in owner)
    events.end_time = elapsed
    return events
