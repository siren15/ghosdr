// Lightweight spectrum trace. Plotly's scattergl trace forced a WebGL rebuild
// on every y restyle, which stalled the browser's audio reader during tuning.
// A 2D canvas keeps the same absolute frequency axis and band overlay while
// staying cheap enough to redraw at the waterfall's frame rate.

const COLOR_SCHEME = window.matchMedia('(prefers-color-scheme: dark)');
const isDarkTheme = () => {
  const explicit = document.documentElement.dataset.ghosdrTheme;
  return explicit ? explicit === 'dark' : COLOR_SCHEME.matches;
};

const FALLBACK_COLORS = {
  text: '#1C1917',
  muted: '#57534E',
  grid: 'rgba(68,64,60,0.14)',
  border: 'rgba(68,64,60,0.22)',
  surface: '#EFEDE9',
  series: '#57534E',
  center: '#D97706',
  bands: ['#D97706', '#2563EB', '#16A34A', '#A8A29E', '#DC2626'],
};

function readColors() {
  const styles = getComputedStyle(document.documentElement);
  const get = (name, fallback) => styles.getPropertyValue(name).trim() || fallback;
  return {
    text: get('--text', FALLBACK_COLORS.text),
    muted: get('--muted', FALLBACK_COLORS.muted),
    grid: get('--soft-border', FALLBACK_COLORS.grid),
    border: get('--border', FALLBACK_COLORS.border),
    surface: get('--surface', FALLBACK_COLORS.surface),
    series: get('--primary-end', get('--primary', FALLBACK_COLORS.series)),
    center: get('--warning', FALLBACK_COLORS.center),
    bands: [
      get('--warning', FALLBACK_COLORS.bands[0]),
      get('--info', FALLBACK_COLORS.bands[1]),
      get('--success', FALLBACK_COLORS.bands[2]),
      get('--accent', FALLBACK_COLORS.bands[3]),
      get('--error', FALLBACK_COLORS.bands[4]),
    ],
  };
}

function niceStep(range) {
  if (!(range > 0)) return 1;
  const raw = range / 5;
  const magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
  const normalized = raw / magnitude;
  const multiple = normalized < 1.5 ? 1 : normalized < 3 ? 2 : normalized < 7 ? 5 : 10;
  return multiple * magnitude;
}

function tickDecimals(step) {
  if (step < 0.01) return 3;
  if (step < 1) return 2;
  if (step < 10) return 1;
  return 0;
}

export default {
  name: 'ghosdr-spectrum',
  props: {
    width: 800,
    height: 320,
    values: [],
    min: 0,
    max: 0,
    center: 0,
    show_bands: false,
    bands: [],
    selected_band: '',
  },
  template: `
    <canvas ref="canvas" :style="{
      display: 'block',
      width: '100%',
      height: height + 'px',
      background: 'var(--background)',
    }"></canvas>
  `,
  data() {
    return {
      colors: readColors(),
      ctx: null,
      cssWidth: this.width,
      cssHeight: this.height,
      dpr: window.devicePixelRatio || 1,
      samples: new Float64Array(0),
    };
  },
  mounted() {
    this.resize();
    // CSS width is 100%, so the backing store must follow the rendered box.
    // A fixed 800x320 store stretched by CSS made text and the trace blurry
    // and distorted the frequency axis whenever the card changed width.
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.$refs.canvas);
    window.addEventListener('resize', this.resize);
    COLOR_SCHEME.addEventListener('change', this.onSchemeChange);
    this.themeObserver = new MutationObserver(this.onSchemeChange);
    this.themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-ghosdr-theme'],
    });
  },
  beforeUnmount() {
    window.removeEventListener('resize', this.resize);
    this.resizeObserver?.disconnect();
    COLOR_SCHEME.removeEventListener('change', this.onSchemeChange);
    this.themeObserver?.disconnect();
  },
  watch: {
    values: 'draw',
    min: 'draw',
    max: 'draw',
    center: 'draw',
    show_bands: 'draw',
    bands: 'draw',
    selected_band: 'draw',
    width: 'scheduleResize',
    height: 'scheduleResize',
  },
  methods: {
    onSchemeChange() {
      this.colors = readColors();
      this.draw();
    },
    scheduleResize() {
      this.$nextTick(() => this.resize());
    },
    resize() {
      const canvas = this.$refs.canvas;
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const width = Math.max(1, Math.round(rect.width || canvas.clientWidth || this.width));
      const height = Math.max(1, Math.round(rect.height || canvas.clientHeight || this.height));
      const dpr = window.devicePixelRatio || 1;
      const deviceWidth = Math.max(1, Math.round(width * dpr));
      const deviceHeight = Math.max(1, Math.round(height * dpr));
      if (canvas.width !== deviceWidth || canvas.height !== deviceHeight) {
        canvas.width = deviceWidth;
        canvas.height = deviceHeight;
      }
      this.cssWidth = width;
      this.cssHeight = height;
      this.dpr = dpr;
      this.ctx = canvas.getContext('2d');
      if (this.ctx) this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.draw();
    },
    draw() {
      const ctx = this.ctx;
      if (!ctx) return;
      const width = this.cssWidth;
      const height = this.cssHeight;
      const colors = this.colors;
      ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);

      const left = 54;
      const right = 12;
      const top = this.show_bands ? 30 : 18;
      const bottom = 30;
      const plotWidth = width - left - right;
      const plotHeight = height - top - bottom;
      if (plotWidth <= 0 || plotHeight <= 0) return;

      ctx.strokeStyle = colors.border;
      ctx.lineWidth = 1;
      ctx.strokeRect(left + 0.5, top + 0.5, plotWidth, plotHeight);

      const viewMin = Number(this.min);
      const viewMax = Number(this.max);
      const range = viewMax - viewMin;
      if (!(range > 0)) return;

      const values = this.values || [];
      if (this.samples.length < values.length) {
        this.samples = new Float64Array(values.length);
      }
      let count = 0;
      for (let i = 0; i < values.length; i++) {
        const value = Number(values[i]);
        if (Number.isFinite(value)) this.samples[count++] = value;
      }
      if (!count) return;

      // Percentiles keep a few strong spikes from flattening the whole trace.
      const samples = this.samples.subarray(0, count);
      samples.sort();
      const floor = samples[Math.floor(count * 0.02)];
      const ceiling = samples[Math.min(count - 1, Math.floor(count * 0.998))];
      const span = Math.max(10, ceiling - floor);

      ctx.font = '10px Inter, ui-sans-serif, system-ui, sans-serif';
      ctx.lineWidth = 1;

      // Horizontal dB grid.
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      for (let i = 0; i <= 4; i++) {
        const fraction = i / 4;
        const y = top + plotHeight * (1 - fraction);
        ctx.strokeStyle = colors.grid;
        ctx.beginPath();
        ctx.moveTo(left, Math.round(y) + 0.5);
        ctx.lineTo(left + plotWidth, Math.round(y) + 0.5);
        ctx.stroke();
        ctx.fillStyle = colors.muted;
        ctx.fillText(String(Math.round(floor + span * fraction)), left - 6, y);
      }

      // Absolute MHz grid. The x mapping follows the tuned window, so a retune
      // only redraws the canvas; it never rebuilds WebGL geometry.
      const step = niceStep(range);
      const decimals = tickDecimals(step);
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      const firstTick = Math.ceil(viewMin / step) * step;
      for (let frequency = firstTick; frequency <= viewMax + step * 0.001; frequency += step) {
        const x = left + ((frequency - viewMin) / range) * plotWidth;
        ctx.strokeStyle = colors.grid;
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, top);
        ctx.lineTo(Math.round(x) + 0.5, top + plotHeight);
        ctx.stroke();
        ctx.fillStyle = colors.muted;
        ctx.fillText(frequency.toFixed(decimals), x, top + plotHeight + 6);
      }

      if (this.show_bands && Array.isArray(this.bands)) {
        this.bands.forEach((band, index) => {
          const bandLow = Math.max(Number(band.low), viewMin);
          const bandHigh = Math.min(Number(band.high), viewMax);
          if (!(bandHigh > bandLow)) return;
          const x0 = left + ((bandLow - viewMin) / range) * plotWidth;
          const x1 = left + ((bandHigh - viewMin) / range) * plotWidth;
          ctx.save();
          ctx.globalAlpha = band.name === this.selected_band ? 0.24 : 0.10;
          ctx.fillStyle = colors.bands[index % colors.bands.length];
          ctx.fillRect(x0, top, x1 - x0, plotHeight);
          ctx.restore();
          if (x1 - x0 > 32) {
            ctx.save();
            ctx.beginPath();
            ctx.rect(x0, top, x1 - x0, plotHeight);
            ctx.clip();
            ctx.fillStyle = colors.text;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'top';
            ctx.fillText(band.name, (x0 + x1) / 2, top + 6);
            ctx.restore();
          }
        });
      }

      // Trace first, then a subtle fill down to the floor.
      ctx.beginPath();
      for (let i = 0; i < values.length; i++) {
        const value = Number(values[i]);
        const x = left + (values.length > 1 ? i / (values.length - 1) : 0.5) * plotWidth;
        const level = Number.isFinite(value)
          ? Math.max(0, Math.min(1, (value - floor) / span))
          : 0;
        const y = top + plotHeight * (1 - level);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = colors.series;
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.lineTo(left + plotWidth, top + plotHeight);
      ctx.lineTo(left, top + plotHeight);
      ctx.closePath();
      ctx.globalAlpha = 0.10;
      ctx.fillStyle = colors.series;
      ctx.fill();
      ctx.globalAlpha = 1;

      const center = Number(this.center);
      if (Number.isFinite(center) && center >= viewMin && center <= viewMax) {
        const x = left + ((center - viewMin) / range) * plotWidth;
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = colors.center;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(x, top);
        ctx.lineTo(x, top + plotHeight);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = colors.center;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'bottom';
        ctx.fillText('Tuned', x, top - 4);
      }
    },
  },
};
