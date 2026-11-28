// Plays raw 48 kHz mono float32 PCM streamed from the server into WebAudio.

// HTTP streaming delivers data in small bursts; a few hundred milliseconds of
// lead keeps those bursts from turning into audible holes. Keep the target
// modest so tuning still feels responsive.
const BUFFER_SECONDS = 0.2;
const MAX_LATE_SECONDS = 2.0;
const MAX_EARLY_SECONDS = 0.45;
const SLICE_SECONDS = 0.1;

export default {
  name: 'ghosdr-browser-audio',
  props: {
    enabled: false,
    sampleRate: 48000,
    endpoint: '/audio.pcm'
  },
  template: '<div style="display:none"></div>',
  mounted() {
    this._ctx = null;
    this._abort = null;
    this._nextTime = 0;
    this._sources = new Set();
    this._retryTimer = null;
    this._enabled = this.enabled;
    this._resumeOnClick = () => {
      if (this._ctx) this._ctx.resume();
    };
    document.addEventListener('click', this._resumeOnClick);
    window.ghosdrBrowserAudio = this;
    if (this._enabled) this.start();
  },
  watch: {
    enabled(value) {
      this.setEnabled(value);
    }
  },
  beforeUnmount() {
    document.removeEventListener('click', this._resumeOnClick);
    if (window.ghosdrBrowserAudio === this) delete window.ghosdrBrowserAudio;
    this.stop();
  },
  methods: {
    enablePlayback() {
      this.setEnabled(true);
    },
    disablePlayback() {
      this.setEnabled(false);
    },
    setEnabled(enabled) {
      this._enabled = enabled;
      if (enabled) this.start(); else this.stop();
    },
    async start() {
      if (this._ctx || this._abort) return;
      const AudioContextClass = window.AudioContext || window.webkitAudioContext;
      if (!AudioContextClass) return;
      this._ctx = new AudioContextClass({ sampleRate: this.sampleRate });
      // Do not await resume(): autoplay policies can leave that promise
      // pending when the prop changes after a click. Start the stream now;
      // _resumeOnClick restarts playback on the next interaction if needed.
      this._ctx.resume().catch(() => {});
      // Keep a modest playback buffer so a brief retune or busy render frame
      // cannot create an audible hole.
      this._nextTime = this._ctx.currentTime + BUFFER_SECONDS;
      const abort = new AbortController();
      this._abort = abort;
      try {
        const response = await fetch(this.endpoint, {
          signal: abort.signal,
          cache: 'no-store'
        });
        if (!response.ok || !response.body) throw new Error('audio stream unavailable');
        const reader = response.body.getReader();
        let pending = new Uint8Array(0);
        while (!abort.signal.aborted) {
          const { value, done } = await reader.read();
          if (done) break;
          const merged = new Uint8Array(pending.length + value.length);
          merged.set(pending);
          merged.set(value, pending.length);
          const usable = merged.length - (merged.length % 4);
          pending = merged.slice(usable);
          if (usable) this.play(new Float32Array(merged.buffer, merged.byteOffset, usable / 4));
        }
      } catch (error) {
        if (error.name !== 'AbortError') console.error('ghosdr audio stream failed', error);
      } finally {
        // A finished or failed stream must release its context, otherwise a
        // later enable (or reconnect) looks "already started" and stays silent.
        if (this._abort === abort) {
          this.stop();
          if (this._enabled) {
            this._retryTimer = setTimeout(() => {
              this._retryTimer = null;
              if (this._enabled) this.start();
            }, 1000);
          }
        }
      }
    },
    stop() {
      if (this._retryTimer) {
        clearTimeout(this._retryTimer);
        this._retryTimer = null;
      }
      if (this._abort) {
        this._abort.abort();
        this._abort = null;
      }
      for (const source of this._sources) {
        try { source.stop(); } catch (error) { /* already stopped */ }
      }
      this._sources.clear();
      if (this._ctx) {
        const ctx = this._ctx;
        this._ctx = null;
        ctx.close();
      }
      this._nextTime = 0;
    },
    play(samples) {
      const ctx = this._ctx;
      if (!ctx || !samples.length) return;
      const now = ctx.currentTime;
      // A long stall can leave the schedule behind; start immediately instead
      // of adding another jump forward on top of the missing audio.
      if (this._nextTime < now - MAX_LATE_SECONDS) {
        this._nextTime = now + BUFFER_SECONDS;
      }
      // Schedule in short slices so a large coalesced fetch chunk cannot push
      // playback far into the future. Drop only the stale tail beyond the
      // lead limit; the audio already queued stays gapless.
      const sliceLength = Math.max(
        1,
        Math.round(this.sampleRate * SLICE_SECONDS)
      );
      for (let offset = 0; offset < samples.length; offset += sliceLength) {
        if (this._nextTime > now + MAX_EARLY_SECONDS) break;
        const slice = samples.subarray(
          offset,
          Math.min(offset + sliceLength, samples.length)
        );
        const buffer = ctx.createBuffer(1, slice.length, this.sampleRate);
        buffer.copyToChannel(slice, 0);
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(ctx.destination);
        this._sources.add(source);
        source.onended = () => this._sources.delete(source);
        source.start(this._nextTime);
        this._nextTime += slice.length / this.sampleRate;
      }
    }
  }
}
