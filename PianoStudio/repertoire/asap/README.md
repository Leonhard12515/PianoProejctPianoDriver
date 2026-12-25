# Aligned Scores and Performances (ASAP)

This folder contains original piano score and performance MIDI files from the authors’ v1.1 release. The local catalog keeps the source piece title, composer, score or performance identifier, duration, hash and a link to each original file. Several recordings can represent the same composition. [ASAP v1.1](https://github.com/fosfrancesco/asap-dataset/tree/v1.1)

Francesco Foscarin, Andrew McLeod, Philippe Rigaux, Florent Jacquemard and Masahiko Sakai. “ASAP: a dataset of aligned scores and performances for piano transcription.” Proceedings of ISMIR, 2020, pp. 534–541. The authors released the dataset under the Creative Commons Attribution–NonCommercial–ShareAlike 4.0 International license. [License text](LICENSE.md)

The MIDI bytes are preserved. The local index omits exact duplicates and files that have no sounding piano-range notes. Each entry in `catalog.jsonl` identifies its upstream file even if the local filename has changed.

The v1.1 archive supplied 1,302 MIDI files. All passed the local parser and piano-range note checks. The catalog contains 1,299 files after exact duplicates, including the project’s existing Bach score and recording, were omitted.
