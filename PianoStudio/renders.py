"""Content-addressed local PianistTransformer renders, shared between browser sessions."""

import argparse
import hashlib
import json
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass

from filelock import FileLock, Timeout

import render_midi
from .library import ROOT, Piece

parser = argparse.ArgumentParser(add_help=False)
render_midi.add_model_options(parser)
DEFAULTS = vars(parser.parse_args([]))


def options(data):
    values = dict(DEFAULTS)
    for name, default in DEFAULTS.items():
        v = data.get(name, default)
        if name == "seed" and v in (None, ""):
            continue
        try:
            if isinstance(v, bool):
                raise ValueError()
            if name in ("max_tempo", "seed"):
                if isinstance(v, float) and not v.is_integer():
                    raise ValueError()
                values[name] = int(v)
            else:
                values[name] = float(v)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"Enter a valid {name.replace('_', ' ')}.") from None
    render_midi.validate_model_options(argparse.Namespace(**values))
    return values


@dataclass
class RenderJob:
    key: str
    piece: Piece
    params: dict
    state: str = "queued"
    started: float = 0
    message: str = ""

    def status(self):
        result = dict(state=self.state, key=self.key)
        if self.state == "rendering":
            result["seconds"] = int(time.monotonic() - self.started)
        if self.message:
            result["message"] = self.message
        return result

    def summary(self):
        p = self.piece
        # JavaScript cannot represent every integer seed as a Number.
        model = dict(self.params)
        if model["seed"] is not None:
            model["seed"] = str(model["seed"])
        return dict(self.status(), piece=dict(id=p.id, title=p.title, composer=p.composer,
                    collection=p.collection, duration=p.duration, paired=bool(p.score)), model=model)


class Renders:
    def __init__(self, data):
        self.directory = data / "renders"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.jobs = {}
        self.pending = deque()
        self.finished = deque()
        self.active = None
        self.process = None
        self.worker = None
        self.closed = threading.Event()
        model = ROOT / "PianistTransformer"
        self.python = next((p for p in (model / ".venv/bin/python", model / ".venv/Scripts/python.exe")
                            if p.is_file()), None)
        weights = sorted((model / "models/sft").glob("*"))
        files = [ROOT / "render_midi.py", model / "src/model/generate.py", model / "src/utils/midi.py",
                 model / "src/model/pianoformer.py", *weights]
        # The AI model is optional. A plain download of the studio plays MIDI files without it.
        self.available = (self.python is not None and (model / "models/sft/model.safetensors").is_file()
                          and all(f.exists() for f in files))
        self.version = str([(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in files if f.exists()])

    def key(self, path, params):
        h = hashlib.sha256(path.read_bytes())
        h.update(self.version.encode())
        h.update(json.dumps(params, sort_keys=True).encode())
        return h.hexdigest()

    def snapshot(self):
        with self.lock:
            keys = ([self.active] if self.active else []) + list(self.pending) + list(self.finished)
            return [self.jobs[key].summary() for key in keys]

    def remember(self, job):
        # Called under the lock. Completed MIDI files outlive this session history.
        if job.key in self.finished:
            self.finished.remove(job.key)
        self.finished.appendleft(job.key)
        if len(self.finished) > 12:
            del self.jobs[self.finished.pop()]

    def lookup(self, piece, params, start=False):
        key = self.key(piece.score or piece.original, params)
        dest = self.directory / (key + ".mid")
        with self.lock:
            if self.closed.is_set():
                raise ValueError("The studio is shutting down.")
            job = self.jobs.get(key)
            if job and job.state in ("queued", "rendering"):
                return job.status()
            if dest.is_file():
                if start:
                    job = self.jobs[key] = RenderJob(key, piece, params, state="ready")
                    self.remember(job)
                return dict(state="ready", key=key)
            if not start:
                return job.status() if job and job.state == "error" else dict(state="absent", key=key)
            if not self.available:
                raise ValueError("AI interpretations need the optional PianistTransformer model, "
                                 "which is not installed in this copy.")
            if key in self.finished:
                self.finished.remove(key)
            job = self.jobs[key] = RenderJob(key, piece, params)
            self.pending.append(key)
            if self.worker is None:
                self.worker = threading.Thread(target=self.drain, name="piano-render-queue", daemon=True)
                self.worker.start()
            return job.status()

    def drain(self):
        while True:
            with self.lock:
                if self.closed.is_set() or not self.pending:
                    self.worker = None
                    return
                self.active = self.pending.popleft()
                job = self.jobs[self.active]
                job.state = "rendering"
                job.started = time.monotonic()
            try:
                self.run(job.piece.score or job.piece.original, self.directory / (job.key + ".mid"), job.params)
            except Exception as error:
                state, message = "error", str(error) or "The local renderer exited early."
            else:
                state, message = "ready", ""
            with self.lock:
                self.process = None
                self.active = None
                job.state, job.message = state, message
                self.remember(job)

    def run(self, source, dest, params):
        command = [str(self.python), str(ROOT / "render_midi.py"),
                   "--input", str(source), "--output", str(dest)]
        for name, value in params.items():
            if value is not None:
                command.extend(["--" + name.replace("_", "-"), str(value)])
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        env.setdefault("OMP_NUM_THREADS", "3")
        env.setdefault("MKL_NUM_THREADS", "3")
        # Other local studios can share the cache. Wait for their atomic result.
        lock = FileLock(str(dest) + ".lock")
        while not self.closed.is_set():
            try:
                lock.acquire(timeout=.25)
                break
            except Timeout:
                continue
        else:
            raise ValueError("Studio closed.")
        try:
            if dest.is_file():
                return
            with self.lock:
                if self.closed.is_set():
                    raise ValueError("Studio closed.")
                proc = self.process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL,
                                                       stderr=subprocess.PIPE, text=True)
                if hasattr(os, "setpriority"):
                    try:
                        os.setpriority(os.PRIO_PROCESS, proc.pid, 10)
                    except OSError:
                        pass
            _, errors = proc.communicate()
            if proc.returncode or not dest.is_file():
                lines = errors.strip().splitlines()
                raise ValueError(lines[-1] if lines else "The local renderer exited without a MIDI file.")
        finally:
            lock.release()

    def close(self):
        with self.lock:
            self.closed.set()
            proc, worker = self.process, self.worker
            if proc and proc.poll() is None:
                proc.terminate()
        if worker:
            worker.join(timeout=4)
            if worker.is_alive() and proc and proc.poll() is None:
                proc.kill()
            worker.join()

    def version_path(self, piece, version, params):
        if version == "original":
            return piece.original
        if version == "score" and piece.score:
            return piece.score
        if version != "generated":
            raise ValueError("Unknown interpretation.")
        status = self.lookup(piece, params)
        if status["state"] != "ready":
            raise ValueError("Generate this interpretation first.")
        return self.directory / (status["key"] + ".mid")
