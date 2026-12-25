# GiantMIDI-Piano v1.2

10,110 playable original performance files from the full publisher-supplied MIDI archive. The catalog preserves the original archive member name, recording or release provenance, SHA-256, duration, and piano-range note-on count. [Dataset](https://github.com/bytedance/GiantMIDI-Piano) · [Archive](https://drive.google.com/file/d/1BDEPaEWFEB2ADquS1VYp5iLZYVngw799/view)

Qiuqiang Kong, Bochen Li, Jitong Chen, and Yuxuan Wang. The authors publish the collection under Creative Commons Attribution 4.0 International and supply their disclaimer with the official download link. [License terms](https://creativecommons.org/licenses/by/4.0/) · [Publisher disclaimer](https://github.com/bytedance/GiantMIDI-Piano/blob/master/disclaimer.md)

Qiuqiang Kong et al., “GiantMIDI-Piano: A large-scale MIDI dataset for classical piano music,” 2020. Metadata reflects the authors’ automatic matches between recordings and score titles. [Paper](https://arxiv.org/abs/2010.07061)

The archive SHA-256 is `41549405bcaeed4783e366f61236db4203c9b5d846fd8e0fee59bcf2658a23b7`. The importer checked ZIP CRCs, parsed each retained MIDI, and compared timing and note counts with Mido on 45 sampled files. It found 743 identical copies and 2 files without playable piano notes or positive duration.
