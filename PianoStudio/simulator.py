"""Run the repository's actual Mega sketch on its native mock clock and I²C bus."""

import ctypes
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from MidiDriver.play_midi import Uno
from .library import ROOT


class FirmwarePort:
    def __init__(self, image):
        self.board = ctypes.CDLL(str(image))
        self.board.boot.restype = None
        self.board.receive.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.board.receive.restype = self.board.advanceTo.restype = None
        self.board.advanceTo.argtypes = [ctypes.c_uint32]
        self.board.drainReplies.restype = self.board.outputEdges.restype = ctypes.c_char_p
        self.board.boot()
        self.start = time.monotonic()
        self.buffer = bytearray()

    def write(self, raw):
        self.board.advanceTo(int((time.monotonic()-self.start) * 1000))
        self.board.receive(raw, len(raw))
        self.buffer.extend(self.board.drainReplies())
        return len(raw)

    @property
    def in_waiting(self):
        return len(self.buffer)

    def read(self, size):
        raw = bytes(self.buffer[:size])
        del self.buffer[:size]
        return raw


class Simulator:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory()
        self.image = Path(self.temp.name) / "mega.so"
        tests = ROOT / "tests/firmware"
        subprocess.run(["g++", "-std=c++14", "-shared", "-fPIC", "-O2", "-I", str(tests),
                        str(tests / "queue_link.cpp"), "-o", str(self.image)], check=True)
        self.last_edges = []

    @contextmanager
    def session(self, port, *, on_ack=None):
        if port != "simulated-mega":
            raise ValueError("Select the simulated Mega.")
        # Each new connection boots with fresh sketch RAM, including C++ static locals.
        with tempfile.TemporaryDirectory(dir=self.temp.name) as folder:
            device = FirmwarePort(shutil.copy(self.image, folder))
            uno = Uno(device, on_ack)
            try:
                uno.exchange(["STOP"])
                yield uno
            finally:
                uno._write_lines(["STOP"])
                uno.wait()
                self.last_edges = [tuple(map(int, line.split())) for line in device.board.outputEdges().splitlines()]
