"""Download the larger song collections from their publishers when the user asks.

Each collection's song list (titles, durations, SHA-256 digests and paths) is a
release asset pinned by its own SHA-256. The MIDI files come straight from the
original publisher. A downloaded file is kept only when its SHA-256 is in the
song list, so every installed song is byte-identical to the published library.
"""

import hashlib
import io
import json
import lzma
import os
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import PurePosixPath

from . import catalog

CATALOG_URL = "https://github.com/Leonhard12515/PianoProejctPianoDriver/releases/download/song-catalogs-v1"
HEADERS = {"User-Agent": "PianoAtelier/1"}
MIDI_SUFFIXES = (".mid", ".midi")
MAX_MIDI_BYTES = 16 * 1024 * 1024
MAX_EDITION_BYTES = 64 * 1024 * 1024  # A single Mutopia MIDI or MIDI ZIP.
SPARE_BYTES = 300_000_000  # Room for the search index and the song list.
ERRORS = (OSError, ValueError, KeyError, EOFError, HTTPException, lzma.LZMAError, tarfile.TarError, zipfile.BadZipFile)


class Cancelled(Exception):
    pass


class ResumeRefused(OSError):
    pass


@dataclass(frozen=True)
class Collection:
    key: str             # Folder in PianoStudio/repertoire.
    songs: int
    download: int        # Bytes fetched from the publisher, approximately.
    disk: int            # Space used by the installed files, approximately.
    license: str
    kind: str            # "mutopia" (one request per edition), "zip" or "tar".
    manifest_sha256: str
    url: str = ""
    publisher: str = ""
    noncommercial: bool = False

    @property
    def name(self):
        return catalog.NAMES.get(self.key, self.key)


GOOGLE_DRIVE = "https://drive.usercontent.google.com/download?export=download&confirm=t&id="
COLLECTIONS = (
    Collection("mutopia", 4940, 55_000_000, 54_407_168, "Public domain, CC BY and CC BY-SA", "mutopia",
               "78d9295adb737e104c15c5b1b4b15071c8bc622466c7a113daf6238c63a40bc9",
               publisher="Mutopia Project"),
    Collection("asap", 1299, 59_474_742, 54_046_720, "CC BY-NC-SA 4.0", "zip",
               "4fa51109f57657f63e635e0ff3bf720076537b0db4d62a09a11c56348a7020a5",
               "https://codeload.github.com/fosfrancesco/asap-dataset/zip/refs/tags/v1.1", "GitHub", True),
    Collection("pop909", 2873, 50_105_665, 47_525_888, "MIT repository license, songs keep their own rights", "zip",
               "314df5410fc9b749b4e3ea34293256f4174e0ff927ff897ce2349161a07c192c",
               "https://codeload.github.com/music-x-lab/POP909-Dataset/zip/d83e6edba6872a704f5d3b8b32f5cb540088dae6",
               "GitHub"),
    Collection("maestro", 1276, 58_416_533, 87_158_784, "CC BY-NC-SA 4.0", "zip",
               "043c29b2d5cb0aad8e48f1a50f2d9f51e4851e5e0a0498f4825e9fd02d81fe19",
               "https://storage.googleapis.com/magentadata/datasets/maestro/v3.0.0/maestro-v3.0.0-midi.zip",
               "Google Magenta", True),
    Collection("giantmidi", 10110, 192_678_627, 278_036_480, "CC BY 4.0", "zip",
               "66503997a1edeaace48ab9d35855586f68829573b6b7361034251b9c0b4c212b",
               GOOGLE_DRIVE + "1BDEPaEWFEB2ADquS1VYp5iLZYVngw799", "Google Drive"),
    Collection("atepp", 11625, 223_502_602, 320_942_080, "CC BY 4.0", "zip",
               "6d76856cbd22fe1314edc7d3f79002f53052f260983dcd5934cc88f60b41db80",
               GOOGLE_DRIVE + "1Df2KUdqvXtgvhvzx2D10YaQRbpP23rOS", "Google Drive"),
    Collection("pdmx", 183074, 214_395_208, 1_550_635_008, "Public domain and CC0", "tar",
               "4188c4a340eb3ca5dac8e609ad5418832085563f98b3e3fd6ce6da6440068934",
               "https://zenodo.org/records/15571083/files/mid.tar.gz?download=1", "Zenodo"),
    Collection("lakh", 173771, 1_768_163_879, 6_260_727_808, "CC BY 4.0 collection, arrangements keep their own credits",
               "tar", "7bad65663d03d703d5cbc1b7d426556328f6e9cdbff303fdd0a561da59b6172f",
               "http://hog.ee.columbia.edu/craffel/lmd/lmd_full.tar.gz", "Columbia University"),
    # The listed songs end at about 4.8 GB into the 8.5 GB archive. The studio stops there.
    Collection("aria", 643030, 4_800_000_000, 10_945_982_464, "CC BY-NC-SA 4.0", "tar",
               "f0d5254787b542ae099dd9cc24276ad904cdd70545f2cb4e8cab8b0a2a0540a7",
               "https://huggingface.co/datasets/loubb/aria-midi/resolve/main/aria-midi-v1-ext.tar.gz",
               "Hugging Face", True),
)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def song_path(key, file):
    path = PurePosixPath(file)
    if (path.is_absolute() or ".." in path.parts or len(path.parts) < 2 or path.parts[0] != key
            or path.suffix.lower() not in MIDI_SUFFIXES):
        raise ValueError(f"The {catalog.NAMES.get(key, key)} song list contains an invalid file path.")
    return path.as_posix()


class Download(io.RawIOBase):
    """Read an HTTP download. After a dropped connection, continue with a Range request."""

    def __init__(self, url, cancel, progress=None, offset=0):
        super().__init__()
        self.url, self.cancel, self.progress = url, cancel, progress
        self.offset, self.size, self.response = offset, None, None
        self.connect()

    def connect(self):
        headers = dict(HEADERS)
        if self.offset:
            headers["Range"] = f"bytes={self.offset}-"
        try:
            response = urllib.request.urlopen(urllib.request.Request(self.url, headers=headers), timeout=60)
        except urllib.error.HTTPError as error:
            error.close()
            raise
        if self.offset and response.status != 206:
            response.close()
            raise ResumeRefused("The server cannot continue an interrupted download.")
        length = response.headers.get("Content-Length", "")
        if self.size is None and length.isdigit():
            self.size = self.offset + int(length)
        self.response = response

    def readable(self):
        return True

    def readinto(self, buffer):
        for attempt in range(6):
            if self.cancel.is_set():
                raise Cancelled()
            try:
                if self.response is None:
                    self.connect()
                count = self.response.readinto(buffer)
                if not count and self.size is not None and self.offset < self.size:
                    raise ConnectionError("The connection closed before the download finished.")
                self.offset += count
                if self.progress:
                    self.progress(self.offset, self.size)
                return count
            except ResumeRefused:
                raise
            except (OSError, HTTPException):
                self.drop()
                if attempt == 5:
                    raise
                time.sleep(min(30, 2 ** attempt))

    def drop(self):
        if self.response is not None:
            self.response.close()
            self.response = None

    def close(self):
        self.drop()
        super().close()


class Collections:
    """Install collections one at a time in a background thread."""

    def __init__(self, data, *, collections=COLLECTIONS, repertoire=catalog.REPERTOIRE,
                 catalog_url=CATALOG_URL, build=catalog.build, workers=4):
        self.cache = data / "catalogs"
        self.collections = {c.key: c for c in collections}
        self.repertoire, self.catalog_url, self.build, self.workers = repertoire, catalog_url, build, workers
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.thread = None
        self.pending = []
        self.status = {key: dict(state="idle") for key in self.collections}
        self.counts = {}

    def installed(self, key):
        # Called under the lock. Count the active song list once, then after each install.
        if key not in self.counts:
            try:
                with (self.repertoire / key / "catalog.jsonl").open("rb") as handle:
                    self.counts[key] = sum(1 for _ in handle)
            except FileNotFoundError:
                self.counts[key] = 0
        return self.counts[key]

    def started(self, key):
        # A kept partial archive or downloaded songs, also from before the studio was closed.
        folder = self.repertoire / key
        return ((self.cache / f"{key}.zip.part").exists()
                or folder.is_dir() and any(path.is_dir() for path in folder.iterdir()))

    def snapshot(self):
        with self.lock:
            items = [dict(key=c.key, name=c.name, songs=c.songs, installed=self.installed(c.key),
                          started=self.started(c.key), download=c.download, disk=c.disk, license=c.license,
                          publisher=c.publisher, noncommercial=c.noncommercial, **self.status[c.key])
                     for c in self.collections.values()]
            return dict(collections=items, busy=bool(self.thread and self.thread.is_alive()))

    def install(self, key):
        with self.lock:
            if self.cancel.is_set() and self.thread and self.thread.is_alive():
                raise ValueError("The previous download is still stopping. Try again in a moment.")
            if key == "all":
                keys = [k for k in self.collections if self.installed(k) < self.collections[k].songs]
            elif key in self.collections:
                keys = [key]
            else:
                raise ValueError("Choose a song collection.")
            for k in keys:
                if k not in self.pending and self.status[k]["state"] in ("idle", "error"):
                    self.pending.append(k)
                    self.status[k] = dict(state="queued")
            if self.pending and not (self.thread and self.thread.is_alive()):
                self.cancel = threading.Event()
                self.thread = threading.Thread(target=self.run, name="collections", daemon=True)
                self.thread.start()
        return self.snapshot()

    def stop(self):
        with self.lock:
            self.cancel.set()
            for key in self.pending:
                self.status[key] = dict(state="idle")
            self.pending.clear()
        return self.snapshot()

    def update(self, key, **fields):
        with self.lock:
            self.status[key].update(fields)

    def run(self):
        while True:
            with self.lock:
                if not self.pending:
                    return
                key = self.pending.pop(0)
                self.status[key] = dict(state="preparing")
            collection = self.collections[key]
            try:
                count = self.install_one(collection)
            except Cancelled:
                self.update(key, state="idle", message="Download stopped. Click Resume to continue.")
            except ERRORS as error:
                self.update(key, state="error", message=str(error) or "The download failed.")
            else:
                missing = collection.songs - count
                message = f"Installed {count:,} songs." if not missing else (
                    f"Installed {count:,} of {collection.songs:,} songs. The publisher no longer offers {missing:,}.")
                self.update(key, state="idle", message=message)

    def install_one(self, c):
        manifest = self.manifest(c)
        self.update(c.key, state="preparing", message="Checking installed songs…")
        want, rows = {}, []
        with lzma.open(manifest, "rt", encoding="utf-8") as handle:
            for line in handle:
                if self.cancel.is_set():
                    raise Cancelled()
                row = json.loads(line)
                path = song_path(c.key, row["file"])
                if (self.repertoire / path).is_file():
                    continue
                want[bytes.fromhex(row["sha256"])] = path
                if c.kind == "mutopia":
                    rows.append(row)
        free = shutil.disk_usage(self.repertoire).free
        needed = c.disk * len(want) // c.songs + SPARE_BYTES + (c.download if c.kind == "zip" else 0)
        if want and free < needed:
            raise OSError(f"{c.name} needs about {needed / 1e9:.1f} GB of free disk space. "
                          f"{free / 1e9:.1f} GB are free.")
        found = [0]
        total = len(want)
        lock = threading.Lock()

        def store(data):
            digest = hashlib.sha256(data).digest()
            with lock:
                path = want.pop(digest, None)
                if path is None:
                    return
                found[0] += 1
                done = found[0]
            target = self.repertoire / path
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            part.write_bytes(data)
            os.replace(part, target)
            self.update(c.key, found=done, wanted=total)

        self.update(c.key, state="downloading", found=0, wanted=total, message=None)
        try:
            if want:
                {"mutopia": self.fetch_editions, "zip": self.fetch_zip, "tar": self.fetch_tar}[c.kind](c, store, want, rows)
        finally:
            count = self.activate(c, manifest)
        return count

    def manifest(self, c):
        path = self.cache / f"{c.key}.jsonl.xz"
        if path.is_file() and sha256_file(path) == c.manifest_sha256:
            return path
        self.update(c.key, state="preparing", message="Downloading the song list…")
        self.cache.mkdir(parents=True, exist_ok=True)
        part = self.cache / f"{c.key}.jsonl.xz.part"
        with Download(f"{self.catalog_url}/{c.key}.jsonl.xz", self.cancel) as stream, part.open("wb") as out:
            shutil.copyfileobj(stream, out, 1 << 20)
        if sha256_file(part) != c.manifest_sha256:
            part.unlink()
            raise ValueError(f"The downloaded {c.name} song list is damaged. Try again.")
        os.replace(part, path)
        return path

    def progress(self, c):
        def report(done, size):
            # An archive is read only up to its last listed song, about c.download bytes.
            total = min(size or c.download, c.download) if c.kind == "tar" else size or c.download
            self.update(c.key, bytes=done, total=total)
        return report

    def fetch_editions(self, c, store, want, rows):
        """Mutopia publishes each edition as a MIDI file or a ZIP of its movements."""
        editions = {}
        for row in rows:
            editions.setdefault(row["midi_source"], []).append(row)

        def fetch(url, members):
            if self.cancel.is_set():
                return
            try:
                with io.BufferedReader(Download(url, self.cancel)) as stream:
                    data = stream.read(MAX_EDITION_BYTES + 1)
                if len(data) > MAX_EDITION_BYTES:
                    return
                if not url.lower().endswith(".zip"):
                    store(data)
                    return
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for row in members:
                        try:
                            store(archive.read(row["archive_member"]))
                        except KeyError:
                            pass
            except Cancelled:
                pass
            except ERRORS:
                pass  # A missing edition stays out of the installed song list.

        with ThreadPoolExecutor(self.workers) as pool:
            list(pool.map(lambda item: fetch(*item), editions.items()))
        if self.cancel.is_set():
            raise Cancelled()

    def fetch_zip(self, c, store, want, rows):
        part = self.cache / f"{c.key}.zip.part"
        offset = part.stat().st_size if part.exists() else 0
        try:
            stream = Download(c.url, self.cancel, self.progress(c), offset)
        except (ResumeRefused, urllib.error.HTTPError) as error:
            if isinstance(error, urllib.error.HTTPError) and error.code != 416:
                raise
            offset = 0  # The server cannot continue the earlier part, or it was already complete.
            stream = Download(c.url, self.cancel, self.progress(c))
        with stream, part.open("ab" if offset else "wb") as out:
            shutil.copyfileobj(stream, out, 1 << 20)
        with part.open("rb") as handle:
            if handle.read(4) != b"PK\x03\x04":
                part.unlink()
                hint = " Google Drive limits how often a file is downloaded. Try again later." if "google" in c.url else ""
                raise OSError(f"{c.publisher} did not send the {c.name} archive.{hint}")
        self.update(c.key, state="installing")
        with zipfile.ZipFile(part) as archive:
            for info in archive.infolist():
                if self.cancel.is_set():
                    raise Cancelled()
                if not want:
                    break
                if (not info.is_dir() and info.filename.lower().endswith(MIDI_SUFFIXES)
                        and info.file_size <= MAX_MIDI_BYTES):
                    store(archive.read(info))
        part.unlink()

    def fetch_tar(self, c, store, want, rows):
        for attempt in range(2):
            try:
                with io.BufferedReader(Download(c.url, self.cancel, self.progress(c)), 1 << 20) as stream, \
                        tarfile.open(fileobj=stream, mode="r|*") as archive:
                    for member in archive:
                        if not want:
                            return  # Every listed song is installed. Skip the rest of the archive.
                        if (member.isfile() and member.name.lower().endswith(MIDI_SUFFIXES)
                                and member.size <= MAX_MIDI_BYTES):
                            store(archive.extractfile(member).read())
                return
            except ResumeRefused:
                # Start again from the beginning. Songs already written are skipped quickly.
                if attempt:
                    raise

    def activate(self, c, manifest):
        """List the installed songs, then rebuild the search index once."""
        self.update(c.key, state="indexing", message="Adding songs to the library…")
        folder = self.repertoire / c.key
        target = folder / "catalog.jsonl"
        count = 0
        if folder.is_dir():
            part = folder / "catalog.jsonl.part"
            with lzma.open(manifest, "rt", encoding="utf-8") as source, part.open("w", encoding="utf-8") as out:
                for line in source:
                    if (self.repertoire / song_path(c.key, json.loads(line)["file"])).is_file():
                        out.write(line)
                        count += 1
            if count:
                os.replace(part, target)
            else:
                part.unlink()
                target.unlink(missing_ok=True)
        with self.lock:
            self.counts[c.key] = count
        self.build()  # Returns at once when no song list changed.
        return count
