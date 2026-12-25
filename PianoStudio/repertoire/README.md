# Song library

Piano Atelier includes 200 public-domain keyboard pieces from the Mutopia Project. They are in `midi/` and listed in `catalog.json`.

Nine larger collections are downloaded from their publishers when you ask for them. In the studio, scroll to **More songs** and click **Download** beside a collection, or **Download all**. The songs appear in the library when the download finishes. If a download stops, or you close Piano Atelier during a download, click **Resume**. Songs that were already downloaded are kept. A dropped connection is continued where it stopped. After **Stop** or a restart, PDMX, Lakh MIDI and Aria-MIDI download their archive again from the start and skip the songs already saved.

| Collection | Songs | Download | License | What you can select |
| --- | ---: | ---: | --- | --- |
| Mutopia | 4,940 | about 55 MB | Public domain, CC BY, CC BY-SA | Typeset scores, with movements listed individually. [Credits](mutopia/README.md) |
| ASAP | 1,299 | 59 MB | CC BY-NC-SA 4.0, **non-commercial** | Written classical piano scores and pianist performances. [Credits](asap/README.md) |
| POP909 | 2,873 | 50 MB | MIT repository license. The songs keep their own rights. | Pop song arrangements and alternative versions. [Credits](pop909/README.md) |
| MAESTRO | 1,276 | 58 MB | CC BY-NC-SA 4.0, **non-commercial** | Disklavier recordings from the International Piano-e-Competition. [Credits](maestro/README.md) |
| GiantMIDI-Piano | 10,110 | 193 MB | CC BY 4.0 | Classical piano performance transcriptions. [Credits](giantmidi/README.md) |
| ATEPP | 11,625 | 224 MB | CC BY 4.0 | Classical piano performances with pianist and repertoire credits. [Credits](atepp/README.md) |
| PDMX | 183,074 | 214 MB | Public domain, CC0 | MuseScore editions from the publishers’ recommended subset. [Credits](pdmx/README.md) |
| Lakh MIDI | 173,771 | 1.8 GB | CC BY 4.0 collection. Arrangements keep their own credits. | Multi-instrument arrangements with searchable source filenames. [Credits](lakh/README.md) |
| Aria-MIDI | 643,030 | about 4.8 GB | CC BY-NC-SA 4.0, **non-commercial** | Solo-piano performance transcriptions, including excerpts. [Credits](aria/README.md) |

Together the nine collections download about 7.5 GB and use about 20 GB of disk space. Aria-MIDI alone uses about 11 GB. Its archive is 8.5 GB, but the studio stops reading it after the last listed song, about 4.8 GB in.

## How downloads work

Each collection has a song list with titles, durations, file paths and a SHA-256 checksum for every file. The song lists are published as assets of this repository's `song-catalogs-v1` release, and the studio checks each list against a checksum stored in `PianoStudio/song_collections.py`. The MIDI files come from the original publisher. The studio keeps a downloaded file only when its checksum is in the song list, so every installed song is byte-identical to the published library. If a publisher no longer offers a file, the studio reports how many songs it could not install.

Each installed collection keeps a `catalog.jsonl` song list in its folder. Credits and license terms vary by collection and sometimes by edition. Some source names are approximate or missing. The original MIDI bytes preserve the available recording and arrangement credits.

The studio builds a local SQLite search index from the song lists. Byte-identical files share a single entry in the song picker. The index is rebuilt after each download.
