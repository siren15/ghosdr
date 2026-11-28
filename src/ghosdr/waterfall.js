// Scrolling waterfall of the tuned SDR spectrum. Python pushes one raw dB row
// per frame through the `rows` prop; colour mapping happens here.

// Two families only: Warm stone for the noise floor, amber for stronger
// signals. Keeping one accent hue makes peaks obvious without a rainbow ramp.
const LIGHT_STOPS = [
  [0.00, 250, 249, 247], // #FAF9F7 background
  [0.24, 239, 237, 233], // #EFEDE9 surface
  [0.50, 168, 162, 158], // #A8A29E accent
  [0.76, 217, 119, 6],   // #D97706 warning
  [1.00, 180, 83, 9],    // deeper amber for the strongest peaks
];
const DARK_STOPS = [
  [0.00, 22, 22, 21],    // #161615 background
  [0.24, 36, 36, 35],    // #242423 surface
  [0.50, 167, 162, 159], // #A7A29F accent
  [0.76, 251, 191, 36],  // #FBBF24 warning
  [1.00, 253, 230, 138], // lighter amber for the strongest peaks
];
const COLOR_SCHEME = window.matchMedia('(prefers-color-scheme: dark)');

// The app's explicit light/dark choice wins over the OS preference. With no
// saved choice the document has no theme attribute, so fall back to the OS.
const isDarkTheme = () => {
  const explicit = document.documentElement.dataset.ghosdrTheme;
  return explicit ? explicit === 'dark' : COLOR_SCHEME.matches;
};

function buildPalette(stops) {
  const palette = new Uint8Array(256 * 3);
  let stop = 0;
  for (let i = 0; i < 256; i++) {
    const t = i / 255;
    while (stop < stops.length - 2 && t > stops[stop + 1][0]) stop++;
    const [aAt, ar, ag, ab] = stops[stop];
    const [bAt, br, bg, bb] = stops[stop + 1];
    const f = (t - aAt) / (bAt - aAt);
    palette[i * 3] = Math.round(ar + (br - ar) * f);
    palette[i * 3 + 1] = Math.round(ag + (bg - ag) * f);
    palette[i * 3 + 2] = Math.round(ab + (bb - ab) * f);
  }
  return palette;
}

const paletteForScheme = () =>
  buildPalette(isDarkTheme() ? DARK_STOPS : LIGHT_STOPS);

const clamp01 = (value) => Math.max(0, Math.min(1, value));

function percentile(sorted, fraction) {
  return sorted[Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * fraction))];
}

export default {
  name: 'ghosdr-waterfall',
  props: {
    width: 800,
    height: 300,
    rows: [],
    min: 0,
    max: 0,
    center: 0,
  },
  template: `
    <div class="ghosdr-waterfall" style="position: relative; width: 100%">
      <canvas ref="canvas" :style="{ display: 'block', width: '100%', height: height + 'px', background: 'var(--background)', imageRendering: 'pixelated' }"></canvas>
      <div ref="marker" :style="markerStyle"
        :data-min="min" :data-max="max" :data-center="center"></div>
    </div>
  `,
  data() {
    return {
      palette: paletteForScheme(),
      floor: null,
      ceiling: null,
      ctx: null,
      image: null,
      raw: new Float64Array(800),
      sorted: new Float64Array(800),
    };
  },
  mounted() {
    this.resize();
    COLOR_SCHEME.addEventListener('change', this.onSchemeChange);
    this.themeObserver = new MutationObserver(this.onSchemeChange);
    this.themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-ghosdr-theme'],
    });
  },
  beforeUnmount() {
    COLOR_SCHEME.removeEventListener('change', this.onSchemeChange);
    this.themeObserver?.disconnect();
  },
  computed: {
    markerStyle() {
      const base = {
        position: 'absolute',
        top: '0',
        bottom: '0',
        width: '0',
        borderLeft: '2px dashed var(--warning)',
        boxShadow: '0 0 6px var(--primary-glow)',
        pointerEvents: 'none',
        zIndex: '1',
      };
      const min = Number(this.min);
      const max = Number(this.max);
      const center = Number(this.center);
      if (
        !Number.isFinite(min) || !Number.isFinite(max) || !(max > min) ||
        !Number.isFinite(center) || center < min || center > max
      ) {
        return { ...base, display: 'none' };
      }
      // The host is inset to the spectrum plot area, so the same fraction
      // puts the tuned line directly below the spectrum's Tuned marker.
      return {
        ...base,
        display: 'block',
        left: `${((center - min) / (max - min)) * 100}%`,
      };
    },
  },
  watch: {
    rows: 'draw',
    width: 'resize',
    height: 'resize'
  },
  methods: {
    onSchemeChange() {
      this.palette = paletteForScheme();
      const canvas = this.ctx?.canvas;
      if (canvas) this.ctx.clearRect(0, 0, canvas.width, canvas.height);
      this.draw();
    },
    resize() {
      const canvas = this.$refs.canvas;
      if (!canvas) return;
      canvas.width = this.width;
      canvas.height = this.height;
      this.ctx = canvas.getContext('2d', { willReadFrequently: true });
      this.image = this.ctx ? this.ctx.createImageData(this.width, 1) : null;
      this.raw = new Float64Array(this.width);
      this.sorted = new Float64Array(this.width);
      this.draw();
    },
    draw() {
      const ctx = this.ctx;
      const image = this.image;
      if (!ctx || !image) return;

      // newest row at the top, everything else shifts down by one pixel
      ctx.drawImage(ctx.canvas, 0, 1);

      const row = this.rows || [];
      if (this.raw.length < row.length) {
        this.raw = new Float64Array(row.length);
        this.sorted = new Float64Array(row.length);
      }
      const raw = this.raw;
      const sorted = this.sorted;
      let count = 0;
      for (let i = 0; i < row.length; i++) {
        const value = Number(row[i]);
        raw[i] = Number.isFinite(value) ? value : -Infinity;
        if (Number.isFinite(value)) sorted[count++] = value;
      }

      if (!count) {
        // A band change clears the rows; forget the old scale so the next
        // band adapts from scratch instead of inheriting its dynamic range.
        this.floor = null;
        this.ceiling = null;
        for (let x = 0; x < this.width; x++) {
          const p = x * 4;
          image.data[p] = this.palette[0];
          image.data[p + 1] = this.palette[1];
          image.data[p + 2] = this.palette[2];
          image.data[p + 3] = 255;
        }
        ctx.putImageData(image, 0, 0);
        return;
      }

      // TypedArray.sort() is numeric, unlike Array.sort() on numbers.
      const values = sorted.subarray(0, count);
      values.sort();

      // A robust floor/peak keeps the whole band visible as gain, band and
      // frequency change. Peaks raise the ceiling quickly; it falls slowly so
      // the ramp does not flicker when a signal disappears.
      const targetFloor = percentile(values, 0.10);
      const targetCeiling = percentile(values, 0.995);
      if (this.floor === null) {
        this.floor = targetFloor;
        this.ceiling = targetCeiling;
      } else {
        const floorAlpha = targetFloor > this.floor ? 0.35 : 0.04;
        this.floor += (targetFloor - this.floor) * floorAlpha;
        const ceilingAlpha = targetCeiling > this.ceiling ? 0.35 : 0.04;
        this.ceiling += (targetCeiling - this.ceiling) * ceilingAlpha;
      }
      const span = Math.max(10, this.ceiling - this.floor);

      const step = row.length / this.width;
      for (let x = 0; x < this.width; x++) {
        const from = Math.floor(x * step);
        const to = Math.max(from + 1, Math.floor((x + 1) * step));
        let db = -Infinity;
        for (let i = from; i < to && i < row.length; i++) {
          if (raw[i] > db) db = raw[i];
        }
        if (!Number.isFinite(db)) db = this.floor;
        const level = clamp01((db - this.floor) / span);
        const color = Math.round(level * 255) * 3;
        const p = x * 4;
        image.data[p] = this.palette[color];
        image.data[p + 1] = this.palette[color + 1];
        image.data[p + 2] = this.palette[color + 2];
        image.data[p + 3] = 255;
      }
      ctx.putImageData(image, 0, 0);
    }
  }
}
