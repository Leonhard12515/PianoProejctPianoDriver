"""Local Piano Atelier server. Launch with MidiDriver/.venv/bin/python -m PianoStudio.server."""

import argparse
import json
import mimetypes
import os
import signal
import threading
import urllib.request
import webbrowser
from itertools import islice
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from MidiDriver import play_midi
from .song_collections import Collections
from .library import HERE, Library, preview
from .playback import MAX_SPEED, MIN_SPEED, Playback, playback_options
from .renders import DEFAULTS, Renders, options

STATIC = HERE / "static"
# Windows reads MIME types from the registry, which can label scripts text/plain. With nosniff,
# the browser would then refuse to run them, so the site's own file types are fixed here.
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
         ".webp": "image/webp", ".woff": "font/woff", ".woff2": "font/woff2", ".flac": "audio/flac",
         ".json": "application/json", ".txt": "text/plain"}


class Studio:
    def __init__(self, data, simulate=False):
        self.library = Library(data)
        self.collections = Collections(data)
        self.renders = Renders(data)
        self.player = Playback(simulate)

    def api(self, route, data):
        if route == "/api/stop":
            return self.player.stop(data.get("requestId"))
        if route == "/api/seek":
            return self.player.seek(data.get("playbackId"), data.get("position"))
        if route == "/api/queue-remove":
            return self.player.dequeue(data.get("id"))
        if route == "/api/queue-clear":
            return self.player.clear_queue()
        if route == "/api/queue-next":
            return self.player.play_next()
        if route == "/api/collections-install":
            return self.collections.install(data.get("key"))
        if route == "/api/collections-stop":
            return self.collections.stop()
        piece = self.library.get(data.get("piece"))
        params = options(data.get("model", {}))
        if route in ("/api/render", "/api/render-status"):
            return self.renders.lookup(piece, params, start=route == "/api/render")
        version = data.get("version", "original")
        path = self.renders.version_path(piece, version, params)
        speed, pedal, _ = playback_options(data)
        if route == "/api/preview":
            return preview(path, pedal, speed if pedal == "adaptive" else 1.)
        if route == "/api/play":
            return self.player.start(piece, path, version, data.get("port"), data)
        if route == "/api/queue-add":
            return self.player.enqueue(piece, path, version, data.get("port"), data)
        raise ValueError("Unknown action.")


class Handler(BaseHTTPRequestHandler):
    server_version = "PianoAtelier/1"

    def reply(self, status, data, content_type="application/json", cache="no-store"):
        raw = data if isinstance(data, bytes) else json.dumps(data, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def local_request(self):
        port = self.server.server_port
        host = self.headers.get("Host", "")
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if port == 80:
            hosts.update(("localhost", "127.0.0.1"))
        if host not in hosts or self.headers.get("Origin", f"http://{host}") != f"http://{host}":
            self.reply(403, {"error": "Use the local studio address."})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        route = urlsplit(self.path).path
        app = self.server.studio
        if route == "/api/library":
            # Legacy array response. Stream it so even a full export has bounded memory.
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"[")
            delimiter = b""
            try:
                entries = app.library.entries()
                while batch := list(islice(entries, 256)):
                    self.wfile.write(delimiter + json.dumps(batch).encode()[1:-1])
                    delimiter = b","
                self.wfile.write(b"]")
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if route == "/api/library-page":
            params = parse_qs(urlsplit(self.path).query)
            try:
                offset = int(params.get("offset", ["0"])[0])
            except ValueError:
                return self.reply(400, {"error": "Invalid library page."})
            return self.reply(200, app.library.page(params.get("q", [""])[0], params.get("group", ["All"])[0],
                                                    params.get("archive", [""])[0], offset))
        if route == "/api/config":
            return self.reply(200, dict(model=DEFAULTS, returnDefault=play_midi.EXPRESSIVE_KEY_RETURN_MS,
                                        returnMin=play_midi.MIN_KEY_RETURN_MS, returnMax=play_midi.MAX_KEY_RETURN_MS,
                                        speedMin=MIN_SPEED, speedMax=MAX_SPEED, strengthMin=play_midi.MIN_STRENGTH,
                                        strengthDefault=play_midi.ORIGINAL_STRENGTH, strengthMax=play_midi.MAX_STRENGTH,
                                        pianoSeek=True, simulated=bool(app.player.simulator),
                                        generate=app.renders.available))
        if route == "/api/status":
            return self.reply(200, app.player.snapshot())
        if route == "/api/collections":
            return self.reply(200, app.collections.snapshot())
        if route == "/api/renders":
            return self.reply(200, app.renders.snapshot())
        if route == "/api/ports":
            return self.reply(200, app.player.ports())
        path = (STATIC / (unquote(route).lstrip("/") or "index.html")).resolve()
        if not path.is_relative_to(STATIC) or not path.is_file():
            return self.reply(404, {"error": "File not found."})
        kind = TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path)[0] or "application/octet-stream"
        self.reply(200, path.read_bytes(), kind,
                   cache="private, max-age=86400" if path.suffix in (".flac", ".webp", ".woff2") else "no-cache")

    def do_POST(self):
        if not self.local_request():
            return
        # A same-origin custom header also prevents cross-site HTML form submissions to USB.
        if self.headers.get("X-Piano-Studio") != "1":
            return self.reply(403, {"error": "Use the controls in the local studio."})
        route = urlsplit(self.path).path
        try:
            size = int(self.headers.get("Content-Length", 0))
            limit = 16*1024*1024 if route == "/api/upload" else 16384
            if not 0 <= size <= limit:
                return self.reply(413, {"error": "This file is too large. The MIDI import limit is 16 MiB."})
            body = self.rfile.read(size)
            if route == "/api/upload":
                name = unquote(self.headers.get("X-Midi-Filename", ""))
                piece = self.server.studio.library.upload(name, body)
                result = dict(id=piece.id, item=dict(id=piece.id, title=piece.title, composer=piece.composer,
                              duration=piece.duration, collection=piece.collection, paired=False))
            else:
                if self.headers.get_content_type() != "application/json":
                    return self.reply(415, {"error": "Expected JSON."})
                data = json.loads(body)
                if not isinstance(data, dict) or not isinstance(data.get("model", {}), dict):
                    raise ValueError("Invalid studio request.")
                result = self.server.studio.api(route, data)
            self.reply(200, result)
        except (ValueError, TypeError, EOFError, OverflowError, OSError) as error:
            self.reply(400, {"error": str(error) or "Invalid MIDI or settings."})

    def log_message(self, fmt, *args):
        if not (len(args) > 1 and str(args[1]) == "200"):
            super().log_message(fmt, *args)


class StudioServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR would let a second studio bind the port the first one is using.
    allow_reuse_address = os.name != "nt"


def already_running(url):
    try:
        # Skip any system proxy: the question is only about this computer.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/api/config", timeout=3) as response:
            return "pianoSeek" in json.load(response)
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--simulate", action="store_true", help="use the native simulated Mega")
    parser.add_argument("--data", type=Path, default=HERE / ".local", help="local uploads and render cache")
    parser.add_argument("--open", action="store_true", help="open the studio in the default web browser")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    try:
        server = StudioServer(("127.0.0.1", args.port), Handler)
    except OSError:
        if not already_running(url):
            raise SystemExit(f"Port {args.port} is used by another program. Close it, or start with --port {args.port + 1}.")
        print(f"Piano Atelier is already running at {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        return
    with server:
        server.studio = Studio(args.data, args.simulate)
        def terminate(*_):
            raise KeyboardInterrupt()
        signal.signal(signal.SIGTERM, terminate)
        if hasattr(signal, "SIGHUP"):  # The Mac or Linux terminal window was closed.
            signal.signal(signal.SIGHUP, terminate)
        print(f"Piano Atelier · {url} · "
              f"{'simulated Mega' if args.simulate else 'local USB playback'}", flush=True)
        if args.open:
            print("Keep this window open while you use the studio. Close it to stop.", flush=True)
            threading.Timer(.5, webbrowser.open, (url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.studio.collections.stop()
            server.studio.player.close()
            server.studio.renders.close()


if __name__ == "__main__":
    main()
