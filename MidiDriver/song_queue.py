"""Stream timed strikes into the Mega's RAM queue using its advertised free slots."""

import time
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Strike:
    due_ms: int
    end_ms: int
    line: str

    def command_from(self, offset_ms):
        if not offset_ms:
            return self.line
        route_and_gate = self.line.split(" ", 2)[2]
        return f"QEV {self.due_ms - offset_ms} {route_and_gate}"


@dataclass(frozen=True)
class QueuedResult:
    played: int
    skipped: int
    unsent_skipped: int = 0


def encode_score(score):
    """Keep score order, rounding absolute times to the board's millisecond clock."""
    events = []
    previous_ms = 0
    for when, chord in score:
        due_ms = round(when * 1000)
        if not previous_ms <= due_ms <= 0x7fffffff:
            raise ValueError("Queued strike times must be ordered and fit in 31 bits")
        previous_ms = due_ms
        for command in chord:
            fields = command.split()
            if len(fields) == 4 and fields[0] == "KEY":
                route, duration, duty = map(int, fields[1:])
                if not 1 <= route <= 88:
                    raise ValueError(f"Invalid numbered key in {command}")
            elif len(fields) == 5 and fields[0] == "HIT":
                port, output, duration, duty = map(int, fields[1:])
                if not (1 <= port <= 8 and 0 <= output <= 15):
                    raise ValueError(f"Invalid physical output in {command}")
                route = 128 + (port - 1) * 16 + output
            else:
                return None  # Immediate bench commands use their own playback path.
            events.append(Strike(due_ms, due_ms + duration, f"QEV {due_ms} {route} {duration} {duty}"))
    return events


def reply_error(command, reply):
    detail = reply.decode("ascii", errors="backslashreplace")
    return OSError(f"PianoDriver returned {detail!r} for {command}")


def queue_capacity(uno, stop_event):
    """Return the slot count, zero for an older serial driver, or None on cancellation."""
    replies = uno.exchange(["QCAP"], stop_event=stop_event)
    if replies is None:
        return None
    reply, = replies
    if reply == b"ERR":
        return 0
    if reply == b"ERR COMMAND":
        raise OSError("This sketch does not support MIDI song streaming. Upload the updated Mega sketch.")
    fields = reply.split()
    if len(fields) != 3 or fields[:2] != [b"QCAP", b"1"] or not fields[2].isdigit():
        raise reply_error("QCAP", reply)
    capacity = int(fields[2])
    if not 1 <= capacity <= 65535:
        raise reply_error("QCAP", reply)
    return capacity


def command_ok(uno, command, stop_event):
    replies = uno.exchange([command], stop_event=stop_event)
    if replies is None:
        return False
    reply, = replies
    if reply != b"OK":
        raise reply_error(command, reply)
    return True


def refill(uno, remaining, queued, free, elapsed_ms, stop_event, offset_ms=0):
    """Return the number of expired strikes and whether the batch finished."""
    omitted = 0
    batch = []
    if elapsed_ms is not None:
        elapsed_ms += offset_ms
    # In a dense passage a whole buffer can take longer to transmit than a pulse.
    # Get a fresh board clock after a few serial windows when the sender is catching up.
    if remaining and elapsed_ms is not None and remaining[0].due_ms <= elapsed_ms:
        free = min(free, 12)
    while remaining and len(batch) < free:
        event = remaining.popleft()
        if elapsed_ms is not None and event.end_ms <= elapsed_ms:
            omitted += 1
        else:
            batch.append(event)
    if not batch:
        return omitted, True
    commands = [event.command_from(offset_ms) for event in batch]
    replies = uno.exchange(commands, stop_event=stop_event)
    if replies is None:
        return omitted, False
    if len(replies) != len(commands):
        raise OSError("Arduino returned the wrong number of replies to a queue refill")
    full = False
    accepted = 0
    for event, reply in zip(batch, replies):
        if reply == b"FULL":
            full = True
        elif reply != b"OK":
            raise reply_error(event.command_from(offset_ms), reply)
        elif full:
            raise OSError("Arduino accepted a later event after rejecting an earlier event in the same batch")
        else:
            queued.append(event.due_ms - offset_ms)
            accepted += 1
    remaining.extendleft(reversed(batch[accepted:]))
    return omitted, True


def _stream_segment(uno, events, capacity, key_return_ms, stop_event, on_progress, offset_ms=0):
    """Return the board result, plus host-side omissions even when interrupted."""
    if not events:
        return QueuedResult(0, 0), 0
    if not command_ok(uno, f"QBEGIN {key_return_ms}", stop_event):
        return None, 0
    remaining, queued = deque(events), deque()
    omitted, sent = refill(uno, remaining, queued, capacity, None, stop_event, offset_ms)
    if not sent:
        return None, omitted
    if not queued:
        raise OSError("Arduino song buffer was full before the first strike")
    started = time.monotonic()
    if not command_ok(uno, "QGO", stop_event):
        return None, omitted

    sealed = False
    while True:
        if not remaining and not sealed:
            if not command_ok(uno, "QEND", stop_event):
                return None, omitted
            sealed = True
        # With a full ring the next slot opens when its oldest strike is due. While
        # waiting for a long rest or release, QSTAT also services the link watchdog.
        if sealed or len(queued) == capacity:
            next_ms = events[-1].due_ms - offset_ms if sealed else queued[0]
            now = time.monotonic()
            delay = min(0.25, max(0.05 if sealed else 0.004, started + next_ms / 1000 - now))
            if not uno.wait(now + delay, stop_event=stop_event):
                return None, omitted
        replies = uno.exchange(["QSTAT"], stop_event=stop_event)
        if replies is None:
            return None, omitted
        reply, = replies
        fields = reply.split()
        if (len(fields) not in (5, 6) or fields[0] != b"QSTAT" or fields[1] not in (b"RUN", b"DONE")
                or not all(field.isdigit() for field in fields[2:])):
            raise reply_error("QSTAT", reply)
        free, played, skipped = map(int, fields[2:5])
        elapsed_ms = int(fields[5]) if len(fields) == 6 else None
        submitted = len(events) - len(remaining) - omitted
        if free > capacity or capacity - free > len(queued) or played + skipped > submitted:
            raise reply_error("QSTAT", reply)
        if on_progress is not None:
            clock_ms = elapsed_ms if elapsed_ms is not None else round((time.monotonic() - started) * 1000)
            on_progress(played, skipped + omitted, clock_ms)
        if fields[1] == b"DONE":
            if not sealed or played + skipped != submitted or free != capacity:
                raise OSError(f"Arduino finished with {played + skipped} of {submitted} submitted strikes accounted for")
            return QueuedResult(played, skipped + omitted, omitted), omitted
        while len(queued) > capacity - free:
            queued.popleft()
        if free and not sealed:
            expired, sent = refill(uno, remaining, queued, free, elapsed_ms, stop_event, offset_ms)
            omitted += expired
            if not sent:
                return None, omitted


def stream_score(uno, events, capacity, key_return_ms, stop_event, *, on_progress=None,
                 take_seek=None, seek_return_ms=None):
    if take_seek is None:
        result, _ = _stream_segment(uno, events, capacity, key_return_ms, stop_event, on_progress)
        return result

    played = skipped = unsent = offset = 0
    segment = events

    def progress(nplayed, nskipped, ms):
        if on_progress:
            on_progress(played + nplayed, skipped + nskipped, offset + ms)

    while True:
        result, expired = _stream_segment(uno, segment, capacity, key_return_ms, stop_event, progress, offset)
        position = take_seek()
        if position is None:
            if result is None or stop_event.is_set():
                return None
            return QueuedResult(played + result.played, skipped + result.skipped, unsent + expired)

        # Read the counters before STOP resets them, and release held keys on the same USB connection.
        # Sending both lines together also discards preloaded strikes before starting a new timeline.
        status, stopped = uno.exchange(["QSTAT", "STOP"])
        if stopped != b"OK":
            raise reply_error("STOP", stopped)
        fields = status.split()
        if (len(fields) not in (5, 6) or fields[0] != b"QSTAT" or fields[1] not in (b"RUN", b"DONE")
                or not all(field.isdigit() for field in fields[2:])):
            raise reply_error("QSTAT", status)
        played += int(fields[3])
        skipped += int(fields[4]) + expired
        unsent += expired
        offset = position
        start = bisect_left(events, offset, key=lambda e: e.due_ms)
        segment = events[start:]
        if not segment:
            return QueuedResult(played, skipped, unsent)
        # QBEGIN resets the board's release history. Allow the keys to return before any new attack.
        if not uno.wait(time.monotonic() + (seek_return_ms or key_return_ms) / 1000, stop_event=stop_event):
            return None
