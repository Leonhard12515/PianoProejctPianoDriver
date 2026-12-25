# Aria-MIDI V1 performance excerpts

This installation contains 643,030 distinct, playable MIDI segments extracted from the publisher’s full-edition archive before the download stopped. Each catalog entry includes its original recording ID, segment number, SHA-256, duration and count of piano-range note attacks. The stored MIDI bytes are unchanged. [Dataset and archive links](https://huggingface.co/datasets/loubb/aria-midi)

The archive was partially downloaded, so its complete published checksum could not be verified. Each installed MIDI was read back from disk, hashed and parsed to verify its track structure, timing, and sounding piano notes. 87 distributed samples were independently checked with Mido.

Aria provides inferred musical characteristics and compositional identifiers in place of full score titles. The labels combine available form, key, catalog number and piece number. The final two numbers in a label are the original audio file and segment IDs. 349,510 local excerpts have a composer tag, and 157,773 have a catalog or piece number. These are recording segments and may include multiple performances of a composition.

Louis Bradshaw and Simon Colton, “Aria-MIDI: A Dataset of Piano MIDI Files for Symbolic Music Modeling,” ICLR 2025. The original license and disclaimer are included beside this file. The dataset is distributed under CC BY-NC-SA 4.0. The publisher’s disclaimer addresses rights in underlying third-party content. [Paper](https://openreview.net/forum?id=X5hrhgndxW) · [License](https://creativecommons.org/licenses/by-nc-sa/4.0/)
