// Live audio, two ways:
// - PcmPlayer plays the raw PCM frames from the WebSocket (s16le mono): lowest delay.
// - StreamPlayer plays /api/live.mp3 in an <audio> element: phones treat that as ordinary
//   media, so it keeps playing with the screen locked. It runs a second or two behind.

const JITTER_S = 0.25; // initial buffering, and the target lead when we fall behind
const MAX_LEAD_S = 1.5; // drop audio rather than drift further behind real time

export class PcmPlayer {
  private ctx: AudioContext | null = null;
  private gain: GainNode | null = null;
  private analyser: AnalyserNode | null = null;
  private nextTime = 0;
  private volume = 0.8;

  async start(): Promise<void> {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      this.gain = this.ctx.createGain();
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 512;
      this.gain.gain.value = this.volume;
      this.gain.connect(this.analyser).connect(this.ctx.destination);
    }
    if (this.ctx.state === "suspended") await this.ctx.resume();
    this.nextTime = 0;
  }

  stop(): void {
    void this.ctx?.close();
    this.ctx = this.gain = this.analyser = null;
  }

  setVolume(v: number): void {
    this.volume = v;
    if (this.gain) this.gain.gain.value = v;
  }

  /** Peak level 0..1 of what is playing now, for a meter. */
  level(): number {
    if (!this.analyser) return 0;
    const buf = new Float32Array(this.analyser.fftSize);
    this.analyser.getFloatTimeDomainData(buf);
    let peak = 0;
    for (const v of buf) peak = Math.max(peak, Math.abs(v));
    return peak;
  }

  push(pcm: ArrayBuffer, rate: number): void {
    const ctx = this.ctx;
    if (!ctx || !this.gain || pcm.byteLength < 2) return;
    const samples = new Int16Array(pcm, 0, Math.floor(pcm.byteLength / 2));
    const buffer = ctx.createBuffer(1, samples.length, rate);
    const out = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) out[i] = samples[i] / 32768;
    const now = ctx.currentTime;
    if (this.nextTime < now) this.nextTime = now + JITTER_S;
    if (this.nextTime - now > MAX_LEAD_S) return;
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(this.gain);
    src.start(this.nextTime);
    this.nextTime += buffer.duration;
  }
}

export class StreamPlayer {
  private audio: HTMLAudioElement | null = null;
  private playing = false;
  private retry = 0;
  private retryTimer: number | undefined;
  /** Called when playback is stopped from outside the page (lock screen, headphones). */
  onStop: () => void = () => undefined;
  /** Called when play is pressed on the lock screen after a stop. */
  onPlay: () => void = () => undefined;

  async start(): Promise<void> {
    this.stop();
    this.playing = true;
    const audio = this.element();
    audio.src = this.url();
    this.mediaSession(true);
    await audio.play();
  }

  /** Stop playing. `keepControls` leaves the lock-screen controls up so play can resume. */
  stop(keepControls = false): void {
    window.clearTimeout(this.retryTimer);
    this.playing = false;
    this.retry = 0;
    if (this.audio) {
      this.audio.pause();
      this.audio.removeAttribute("src");
      this.audio.load(); // closes the connection
    }
    if (!keepControls) this.mediaSession(false);
  }

  setVolume(v: number): void {
    if (this.audio) this.audio.volume = v;
  }

  setMetadata(title: string, artist: string): void {
    if (!("mediaSession" in navigator) || !this.playing) return;
    navigator.mediaSession.metadata = new MediaMetadata({
      title,
      artist,
      album: "BCD Control",
      artwork: [{ src: "/favicon.svg", sizes: "any", type: "image/svg+xml" }],
    });
  }

  private url(): string {
    // A fresh URL each time so nothing serves a cached, stale piece of the stream.
    return `/api/live.mp3?t=${Date.now()}`;
  }

  private element(): HTMLAudioElement {
    if (this.audio) return this.audio;
    const audio = new Audio();
    audio.preload = "none";
    audio.setAttribute("playsinline", "");
    // A live stream ends only when the connection drops (restart, network change):
    // reconnect, backing off, for as long as we are meant to be playing.
    const reconnect = () => {
      if (!this.playing) return;
      window.clearTimeout(this.retryTimer);
      const delay = Math.min(1000 * 2 ** this.retry++, 15000);
      this.retryTimer = window.setTimeout(() => {
        if (!this.playing) return;
        audio.src = this.url();
        audio.play().catch(() => reconnect());
      }, delay);
    };
    audio.addEventListener("error", reconnect);
    audio.addEventListener("ended", reconnect);
    audio.addEventListener("playing", () => (this.retry = 0));
    this.audio = audio;
    return audio;
  }

  private mediaSession(on: boolean): void {
    if (!("mediaSession" in navigator)) return;
    const ms = navigator.mediaSession;
    ms.playbackState = on ? "playing" : "none";
    if (!on) {
      ms.metadata = null;
      return;
    }
    // Pausing a live stream would replay stale audio later, so pause means stop.
    const stop = () => {
      this.stop(true);
      ms.playbackState = "paused";
      this.onStop();
    };
    ms.setActionHandler("pause", stop);
    ms.setActionHandler("stop", stop);
    ms.setActionHandler("play", () => this.onPlay());
  }
}
