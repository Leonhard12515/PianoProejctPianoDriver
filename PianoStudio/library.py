"""Local repertoire, immutable imports and musical time maps for comparison."""

import hashlib
import io
import json
import math
import re
import threading
from bisect import bisect_right
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import mido
from MidiDriver.midi_keys import read_key_events
from . import catalog

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BACH = ROOT / "PianistTransformer/data/midis/asap-dataset-master/Bach/Fugue/bwv_846"
REPERTOIRE = HERE / "repertoire"


@dataclass(frozen=True)
class Piece:
    id: str
    title: str
    composer: str
    collection: str
    original: Path
    duration: float
    score: Path | None = None


def inspect_midi(midi):
    if midi.type not in (0, 1) or midi.ticks_per_beat <= 0:
        raise ValueError("Choose a type 0 or 1 MIDI file with metrical timing.")
    if not any(m.type == "note_on" and m.velocity for track in midi.tracks for m in track):
        raise ValueError("This MIDI file contains no notes.")
    return midi.length


class Library:
    def __init__(self, data):
        self.uploads = data / "uploads"
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.pieces = {}
        for path in sorted((ROOT / "ExampleFiles").iterdir()):
            if path.suffix.lower() in (".mid", ".midi"):
                duck = path.stem.lower() == "alle_meine_entchen"
                self.add(Piece("entchen" if duck else "example-" + path.stem,
                               "Alle meine Entchen" if duck else path.stem.replace("_", " "),
                               "Traditional" if duck else "Project MIDI", "Project", path,
                               inspect_midi(mido.MidiFile(path))))
        recording = BACH / "Shi05M.mid"
        if recording.is_file():  # Only present when the optional PianistTransformer data is installed.
            self.add(Piece("bach-846", "Fugue in C major, BWV 846", "Johann Sebastian Bach",
                           "Project", recording, mido.MidiFile(recording).length, BACH / "midi_score.mid"))
        catalog.build()
        for meta in sorted(self.uploads.glob("*/info.json")):
            self.add(self.upload_piece(meta.parent))

    def add(self, piece):
        with self.lock:
            self.pieces[piece.id] = piece

    def get(self, piece_id):
        with self.lock:
            if piece_id in self.pieces:
                return self.pieces[piece_id]
        with closing(catalog.connection()) as db:
            row = db.execute("SELECT * FROM songs WHERE id=?", (piece_id,)).fetchone()
        if row is None:
            raise ValueError("Choose a song from the library.")
        return Piece(row["id"], row["title"], row["composer"], "Repertoire", REPERTOIRE / row["file"], row["duration"])

    def local_entries(self):
        with self.lock:
            return [dict(id=p.id, title=p.title, composer=p.composer, collection=p.collection,
                         duration=p.duration, paired=bool(p.score)) for p in self.pieces.values()]

    @staticmethod
    def catalog_entry(row):
        return dict(id=row["id"], title=row["title"], composer=row["composer"], duration=row["duration"],
                    collection="Repertoire", archive=row["archive"], paired=False)

    def entries(self):
        yield from self.local_entries()
        with closing(catalog.connection()) as db:
            yield from (self.catalog_entry(row) for row in db.execute("SELECT id,title,composer,duration,archive FROM songs"))

    def listing(self):
        return list(self.entries())

    def page(self, term="", group="All", archive="", offset=0, limit=60):
        local = self.local_entries()
        words = list(dict.fromkeys(catalog.folded(term).split()))
        selected = [r for r in local if not archive and group in ("All", r["collection"])
                    and all(w in catalog.folded(r["title"]+" "+r["composer"]) for w in words)]
        selected.sort(key=lambda r: r["collection"] != "Uploads")
        with closing(catalog.connection()) as db:
            archives = {r["archive"]: r["n"] for r in db.execute("SELECT * FROM archives ORDER BY archive")}
            count = sum(archives.values())
            filters, args = [], []
            if archive:
                filters.append("archive = ?")
                args.append(archive)
            # Use the longest indexed word to narrow candidates. Other words can match
            # anywhere in the title, credits, source or aliases, in any order.
            anchor = max((w for w in words if len(w)>=3 and "%" not in w and "_" not in w), key=len, default=None)
            for word in words:
                if word == anchor:
                    filters.append("rowid IN (SELECT rowid FROM song_search WHERE search LIKE ?)")
                    args.append("%" + word + "%")
                else:
                    filters.append("instr(search, ?) > 0")
                    args.append(word)
            where = " WHERE " + " AND ".join(filters) if filters else ""
            hits = 0
            if group in ("All","Repertoire"):
                hits = db.execute("SELECT count(*) FROM songs" + where,args).fetchone()[0] if words else (
                    archives.get(archive,0) if archive else count)
            matched = len(selected) + hits
            offset = max(0,min(offset // limit, max(0,matched-1) // limit))*limit
            rows = selected[offset:offset + limit]
            if hits and len(rows) < limit:
                page = db.execute("SELECT id,title,composer,duration,archive FROM songs" + where +
                                  " ORDER BY priority,sort_title,id LIMIT ? OFFSET ?",
                                  [*args, limit-len(rows), max(0,offset-len(selected))])
                rows.extend(self.catalog_entry(r) for r in page)
        return dict(items=rows, total=count+len(local), matched=matched, offset=offset, limit=limit, archives=archives)

    def upload_piece(self, folder):
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        return Piece("upload-" + folder.name, info["title"], "Imported MIDI", "Uploads",
                     folder / "original.mid", info["duration"])

    def upload(self, name, raw):
        if Path(name).suffix.lower() not in (".mid", ".midi"):
            raise ValueError("Choose a .mid or .midi file.")
        try:
            duration = inspect_midi(mido.MidiFile(file=io.BytesIO(raw)))
        except (OSError, EOFError, IndexError, KeyError, TypeError, ZeroDivisionError, OverflowError) as error:
            raise ValueError("This file could not be read as a Standard MIDI file.") from error
        digest = hashlib.sha256(raw).hexdigest()
        folder = self.uploads / digest
        title = re.sub(r"[\x00-\x1f]", "", Path(name).stem.replace("_", " "))[:180].strip() or "Untitled"
        with self.lock:
            if not folder.exists():
                with TemporaryDirectory(dir=self.uploads) as staging:
                    temp = Path(staging) / "import"
                    temp.mkdir()
                    (temp / "original.mid").write_bytes(raw)
                    (temp / "info.json").write_text(json.dumps(dict(title=title, duration=duration)), encoding="utf-8")
                    temp.rename(folder)
            piece = self.upload_piece(folder)
            self.add(piece)
            return piece


@lru_cache(maxsize=64)
def beat_times(path):
    """Seconds at each score quarter note, integrating every MIDI tempo change."""
    midi = mido.MidiFile(path)
    tempo = 500000
    tick = seconds = 0
    starts, times, tempos = [0], [0], [tempo]
    for msg in midi.merged_track:
        tick += msg.time
        seconds += mido.tick2second(msg.time, midi.ticks_per_beat, tempo)
        if msg.type == "set_tempo":
            tempo = msg.tempo
            starts.append(tick)
            times.append(seconds)
            tempos.append(tempo)
    result = []
    for beat in range(math.ceil(tick / midi.ticks_per_beat) + 1):
        beat_tick = beat * midi.ticks_per_beat
        index = bisect_right(starts, beat_tick) - 1
        result.append(times[index] + mido.tick2second(beat_tick - starts[index], midi.ticks_per_beat, tempos[index]))
    return result


def interpolate(x, xs, ys):
    i = max(0, min(len(xs) - 2, bisect_right(xs, x) - 1))
    return ys[i] + (ys[i+1] - ys[i]) * (x-xs[i]) / (xs[i+1]-xs[i])


@lru_cache(maxsize=1)
def bach_recording_beats():
    def annotations(name):
        return [0.] + [float(line.split()[0]) for line in (BACH / name).read_text(encoding="utf-8").splitlines() if line]
    score = annotations("midi_score_annotations.txt")
    pianist = annotations("Shi05M_annotations.txt")
    return [interpolate(t, score, pianist) for t in beat_times(BACH / "midi_score.mid")]


@lru_cache(maxsize=24)
def preview(path, pedal, adaptive_speed):
    events = read_key_events(path, range(128), hold_pedal=pedal != "off",
                             adaptive_pedal=pedal == "adaptive", speed=adaptive_speed)
    notes, active = [], {}
    for event in events:
        when = event.when * adaptive_speed
        prior = active.pop(event.note, None)
        if prior is not None:
            prior[3] = max(.001, when - prior[0])
        if event.velocity:
            note = [when, event.note, event.velocity, .1]
            notes.append(note)
            active[event.note] = note
    duration = max(mido.MidiFile(path).length, max(n[0] + n[3] for n in notes))
    anchors = bach_recording_beats() if path == BACH / "Shi05M.mid" else beat_times(path)
    return dict(notes=notes, duration=duration, beats=anchors)
