// The transport clock stays in MIDI seconds. Playback rate changes the clock,
// while each sampled piano string keeps its own pitch and decay.
export function beatAt(seconds, beats) {
  if (beats.length < 2) return 0;
  let lo = 0, hi = beats.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (beats[mid] <= seconds) lo = mid;
    else hi = mid;
  }
  return lo + (seconds - beats[lo]) / (beats[lo+1] - beats[lo]);
}

export function timeAt(beat, beats) {
  if (beats.length < 2) return 0;
  const i = Math.max(0, Math.min(beats.length-2, Math.floor(beat)));
  return beats[i] + (beat-i) * (beats[i+1]-beats[i]);
}

export class PianoAudio {
  constructor() {
    this.position = 0;
    this.speed = 1;
    this.strength = 100;
    this.voices = new Set();
    this.token = 0;
    this.playing = false;
    this.loading = false;
  }
  async prepare() {
    if (!this.context) {
      this.context = new AudioContext();
      this.master = this.context.createDynamicsCompressor();
      this.master.connect(this.context.destination);
    }
    await this.context.resume();
    if (!this.bank) this.bank = (async () => {
      const get = async (url) => {
        const response = await fetch(url);
        if (!response.ok) throw new Error('Could not load the local piano samples.');
        return response;
      };
      const list = await (await get('/samples/manifest.json')).json();
      return Promise.all(list.map(async sample => {
        const raw = await (await get('/samples/' + sample.file)).arrayBuffer();
        return {...sample, buffer: await this.context.decodeAudioData(raw)};
      }));
    })().catch(error => { this.bank = null; throw error; });
    this.samples = await this.bank;
  }
  now() {
    if (!this.playing) return this.position;
    return Math.min(this.data.duration, this.position + Math.max(0, this.context.currentTime-this.startTime)*this.speed);
  }
  pause() {
    this.position = this.now();
    this.token++;
    this.playing = this.loading = false;
    clearInterval(this.timer);
    for (const source of this.voices) source.stop();
    this.voices.clear();
  }
  async start() {
    if (!this.data || this.loading) return;
    this.pause();
    const token = this.token;
    this.loading = true;
    try {
      await this.prepare();
      if (token !== this.token) return;
      if (this.position >= this.data.duration) this.position = 0;
      this.startTime = this.context.currentTime + .018;
      this.playing = true;
      this.cursor = 0;
      this.schedule();
      this.timer = setInterval(() => this.schedule(), 40);
    } finally {
      if (token === this.token) this.loading = false;
    }
  }
  schedule() {
    const now = this.now();
    if (now >= this.data.duration) {
      this.pause();
      return;
    }
    const notes = this.data.notes;
    while (this.cursor < notes.length) {
      const [t, pitch, velocity, length] = notes[this.cursor];
      if (t > now+.15*this.speed) break;
      this.cursor++;
      if (t+length <= now) continue;
      const at = Math.max(this.context.currentTime, this.startTime+(t-this.position)/this.speed);
      this.voice(pitch, velocity, at, (t+length-Math.max(t,now))/this.speed, Math.max(0,now-t)/this.speed);
    }
  }
  voice(pitch, velocity, at, length, age) {
    const ctx = this.context;
    // Match the driver's strike_velocity curve before shaping attack level and brightness.
    velocity = Math.max(1, Math.round(this.strength <= 100
      ? velocity * this.strength / 100
      : velocity + (127 - velocity) * (this.strength - 100) / 100));
    const samp = this.samples.find(s => pitch <= s.high) || this.samples.at(-1);
    const rate = 2**((pitch-samp.root)/12);
    const source = ctx.createBufferSource();
    source.buffer = samp.buffer;
    source.playbackRate.value = rate;
    source.loop = true;
    source.loopStart = samp.loopStart;
    source.loopEnd = samp.loopEnd;
    const tone = ctx.createBiquadFilter();
    tone.type = 'lowpass';
    tone.frequency.value = Math.min(ctx.sampleRate*.47, 1100 + 14000*(velocity/127)**1.5);
    const envelope = ctx.createGain();
    const level = .42*(velocity/127)**1.35*Math.exp(-age*.17);
    envelope.gain.setValueAtTime(.00001, at);
    envelope.gain.linearRampToValueAtTime(Math.max(.00002,level), at+.005);
    const off = at+Math.max(.006,length);
    envelope.gain.exponentialRampToValueAtTime(Math.max(.00002,level*Math.exp(-length*.17)), off);
    envelope.gain.exponentialRampToValueAtTime(.00001, off+.15);
    source.connect(tone).connect(envelope).connect(this.master);
    let offset = age*rate;
    if (offset >= samp.loopEnd) offset = samp.loopStart + (offset-samp.loopStart) % (samp.loopEnd-samp.loopStart);
    this.voices.add(source);
    source.onended = () => {
      this.voices.delete(source);
      source.disconnect(); tone.disconnect(); envelope.disconnect();
    };
    source.start(at, offset);
    source.stop(off+.16);
  }
}
