"""Build the local song search index from the downloaded collections."""

import hashlib
import json
import os
import sqlite3
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

HERE = Path(__file__).resolve().parent
REPERTOIRE = HERE / "repertoire"
INDEX = HERE / ".local/repertoire.sqlite3"
NAMES = {"pdmx": "PDMX", "lakh": "Lakh MIDI", "mutopia": "Mutopia", "giantmidi": "GiantMIDI-Piano",
         "maestro": "MAESTRO", "asap": "ASAP", "aria": "Aria-MIDI", "pop909": "POP909", "atepp": "ATEPP"}
FAVORITES = ("fur elise", "gymnopedie no. 1", "clair de lune", "the entertainer", "rondo alla turca")


def folded(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold()
                   if not unicodedata.combining(c))


def connection():
    db = sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def records():
    for row in json.loads((REPERTOIRE / "catalog.json").read_text(encoding="utf-8")):
        yield "Mutopia", "collection-" + Path(row["file"]).stem, row, True
    for manifest in sorted(REPERTOIRE.glob("*/catalog.jsonl")):
        folder = manifest.parent.name
        with manifest.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                yield NAMES.get(folder, folder), row["id"], row, False


def build():
    # A changed manifest triggers a single rebuild even when two studios launch together.
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(INDEX) + ".lock"):
        manifests = [Path(__file__), REPERTOIRE / "catalog.json", *sorted(REPERTOIRE.glob("*/catalog.jsonl"))]
        stamp = json.dumps([(os.path.relpath(p, HERE), p.stat().st_size, p.stat().st_mtime_ns) for p in manifests])
        if INDEX.exists():
            with closing(connection()) as db:
                if db.execute("SELECT value FROM metadata").fetchone()[0] == stamp:
                    return
        with TemporaryDirectory(dir=INDEX.parent) as folder:
            pending = Path(folder) / "songs.db"
            with closing(sqlite3.connect(pending)) as db:
                db.executescript("""
                    PRAGMA journal_mode=OFF;
                    PRAGMA synchronous=OFF;
                    CREATE TABLE metadata(value TEXT);
                    CREATE TABLE songs(id TEXT PRIMARY KEY, title TEXT, composer TEXT, file TEXT,
                        duration REAL, archive TEXT, priority INTEGER, sort_title TEXT, search TEXT);
                """)
                seen = set()

                def rows():
                    for archive, song_id, row, featured in records():
                        digest = row.get("sha256")
                        if not digest:
                            digest = hashlib.sha256((REPERTOIRE / row["file"]).read_bytes()).hexdigest()
                        if digest in seen:
                            continue
                        seen.add(digest)
                        title = row["title"].strip()
                        composer = (row.get("composer") or archive).strip()
                        key = folded(title)
                        priority = 20
                        if featured:
                            priority = next((i for i,name in enumerate(FAVORITES) if name in key), 10)
                        aliases = " ".join(row.get("aliases", ()))
                        performer = row.get("performer") or ""
                        yield (song_id, title, composer, row["file"], row["duration"], archive,
                               priority, key, folded(f"{title} {composer} {archive} {performer} {aliases}"))

                db.executemany("INSERT INTO songs VALUES (?,?,?,?,?,?,?,?,?)", rows())
                db.executescript("""
                    CREATE INDEX song_order ON songs(priority,sort_title,id);
                    CREATE INDEX archive_order ON songs(archive,priority,sort_title,id);
                    CREATE TABLE archives AS SELECT archive, count(*) AS n FROM songs GROUP BY archive;
                    CREATE VIRTUAL TABLE song_search USING fts5(search, content='songs', tokenize='trigram', detail=none);
                    INSERT INTO song_search(song_search) VALUES ('rebuild');
                """)
                db.execute("INSERT INTO metadata VALUES (?)", (stamp,))
                db.commit()
            # Windows refuses to replace a file that a library request has open for a moment.
            for attempt in range(100):
                try:
                    pending.replace(INDEX)
                    break
                except PermissionError:
                    if attempt == 99:
                        raise
                    time.sleep(.1)


if __name__ == "__main__":
    build()
    with closing(connection()) as db:
        for row in db.execute("SELECT * FROM archives ORDER BY archive"):
            print(row["archive"], row["n"])
