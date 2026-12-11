/* Home Fleet Monitor — uPlot wrapper and Canvas2D sparklines.
 *
 * All colours come from CSS custom properties, so a theme switch only needs to
 * dispatch "hfm:theme" and every chart repaints without a reload.
 */

const SERIES_COLORS = {
  accent: "--accent-primary",
  ok: "--state-ok",
  warn: "--state-warn",
  crit: "--state-crit",
  text: "--text-muted",
  grid: "--border-subtle",
  surface: "--bg-surface",
};

const charts = new Set();
const SYNC_KEY = "hfm";

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name);
  return (value || "").trim() || fallback;
}

export function palette() {
  return {
    accent: cssVar(SERIES_COLORS.accent, "#6cb4ee"),
    ok: cssVar(SERIES_COLORS.ok, "#4cc9b0"),
    warn: cssVar(SERIES_COLORS.warn, "#e0a458"),
    crit: cssVar(SERIES_COLORS.crit, "#e05a6d"),
    text: cssVar(SERIES_COLORS.text, "#8b98a5"),
    grid: cssVar(SERIES_COLORS.grid, "#25303d"),
    surface: cssVar(SERIES_COLORS.surface, "#141a22"),
    canvas: cssVar("--bg-canvas", "#0c1015"),
  };
}

function axisStyle() {
  const colors = palette();
  return {
    stroke: colors.text,
    grid: { stroke: colors.grid, width: 1 },
    ticks: { stroke: colors.grid, width: 1 },
    font: "11px ui-monospace, SFMono-Regular, Menlo, monospace",
  };
}

function syncKey() {
  if (typeof window === "undefined" || !window.uPlot) return null;
  return window.uPlot.sync(SYNC_KEY);
}

/**
 * Build a synced time-series chart.
 * opts: { label, color, unit, height, yMin, yMax, decimals }
 */
export function createChart(el, opts = {}) {
  if (!el || !window.uPlot) return null;
  const colors = palette();
  const axis = axisStyle();
  const seriesColor = resolveColor(opts.color, colors.accent);
  const unit = opts.unit || "";
  const decimals = opts.decimals === undefined ? 1 : opts.decimals;
  const height = opts.height || 150;
  const sync = syncKey();

  const axisSide = {
    ...axis,
    size: 48,
    values: (u, splits) => splits.map((v) => `${v.toFixed(decimals)}${unit}`),
  };

  const options = {
    width: Math.max(120, el.clientWidth || 320),
    height,
    padding: [8, 14, 0, 0],
    legend: { show: false },
    cursor: {
      sync: sync ? { key: SYNC_KEY, setSeries: false } : undefined,
      drag: { x: true, y: false, setScale: false },
      points: { size: 5 },
    },
    scales: {
      x: { time: true },
      y: {
        auto: opts.yMin === undefined,
        range: opts.yMin === undefined ? undefined : () => [opts.yMin, opts.yMax],
      },
    },
    axes: [
      { ...axis, size: 28, values: (u, splits) => splits.map(fmtTimeTick) },
      { ...axis, ...axisSide, label: opts.label || "" },
    ],
    series: [
      {},
      {
        label: opts.label || "value",
        stroke: seriesColor,
        fill: hexToRgba(seriesColor, 0.14),
        width: 1.5,
        points: { show: false },
        value: (u, v) => (v === null || v === undefined ? "—" : `${v.toFixed(decimals)}${unit}`),
      },
    ],
  };

  el.replaceChildren();
  const mount = document.createElement("div");
  mount.className = "uplot-mount";
  el.appendChild(mount);
  const plot = new window.uPlot(options, [[], []], mount);
  const entry = { el, plot, opts, resize() { this.plot.setSize({ width: Math.max(120, this.el.clientWidth || 320), height }); } };
  charts.add(entry);

  const observer =
    typeof ResizeObserver !== "undefined"
      ? new ResizeObserver(() => entry.resize())
      : null;
  if (observer) observer.observe(el);
  entry.observer = observer;

  return {
    setData(timestamps, values) {
      const ts = Array.isArray(timestamps) ? timestamps.slice() : [];
      const vals = Array.isArray(values) ? values.map((v) => (Number.isFinite(v) ? v : null)) : [];
      if (!ts.length) {
        plot.setData([[], []]);
        return;
      }
      plot.setData([ts, vals]);
    },
    refreshTheme() {
      const next = palette();
      const stroke = blend(opts.color || next.accent, next);
      plot.axes.forEach((ax) => {
        ax.stroke = () => next.text;
        if (ax.grid) ax.grid.stroke = () => next.grid;
        if (ax.ticks) ax.ticks.stroke = () => next.grid;
      });
      plot.series[1].stroke = () => stroke;
      plot.series[1].fill = () => hexToRgba(stroke, 0.14);
      plot.redraw(true);
    },
    resize() {
      entry.resize();
    },
    destroy() {
      if (observer) observer.disconnect();
      charts.delete(entry);
      plot.destroy();
    },
    get plot() {
      return plot;
    },
  };
}

/** Theme changes affect every registered chart. */
export function refreshAllThemes() {
  for (const entry of charts) {
    try {
      const next = palette();
      entityTheme(entry, next);
    } catch (err) {
      console.error("chart theme refresh failed", err);
    }
  }
}

function entityTheme(entry, colors) {
  const plot = entry.plot;
  plot.axes.forEach((ax) => {
    ax.stroke = () => colors.text;
    if (ax.grid) ax.grid.stroke = () => colors.grid;
    if (ax.ticks) ax.ticks.stroke = () => colors.grid;
  });
  const stroke = entry.opts.color || colors.accent;
  plot.series[1].stroke = () => stroke;
  plot.series[1].fill = () => hexToRgba(stroke, 0.14);
  plot.redraw(true);
}

/** Canvas2D sparkline for overview cards; tolerates empty and flat data. */
export function sparkline(canvas, values, options = {}) {
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(40, canvas.clientWidth || 120);
  const height = Math.max(18, canvas.clientHeight || 28);
  if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
  }
  let ctx = null;
  try {
    ctx = canvas.getContext("2d");
  } catch (err) {
    return; /* canvas disabled or unavailable: the sparkline is optional */
  }
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  const series = (Array.isArray(values) ? values : []).filter((v) => Number.isFinite(v));
  if (series.length < 2) {
    ctx.strokeStyle = palette().grid;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, height - 2);
    ctx.lineTo(width, height - 2);
    ctx.stroke();
    return;
  }

  const pad = 2;
  const min = options.min !== undefined ? options.min : Math.min(...series);
  const max = options.max !== undefined ? options.max : Math.max(...series);
  const span = max - min || 1;
  const step = (width - pad * 2) / Math.max(1, series.length - 1);
  const color = options.color || palette().accent;
  const points = series.map((v, i) => {
    const x = pad + i * step;
    const y = pad + (height - pad * 2) * (1 - (v - min) / span);
    return [x, y];
  });

  if (options.fill !== false) {
    const gradient = ctx.createLinearGradient(0, 0, 0, height);
    gradient.addColorStop(0, hexToRgba(color, 0.28));
    gradient.addColorStop(1, hexToRgba(color, 0));
    ctx.fillStyle = gradient;
    ctx.beginPath();
    ctx.moveTo(points[0][0], height);
    for (const [x, y] of points) ctx.lineTo(x, y);
    ctx.lineTo(points[points.length - 1][0], height);
    ctx.closePath();
    ctx.fill();
  }

  ctx.strokeStyle = color;
  ctx.lineWidth = 1.4;
  ctx.lineJoin = "round";
  ctx.beginPath();
  points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
  ctx.stroke();
}

/* ------------------------------------------------------------------ */
/* helpers                                                             */
/* ------------------------------------------------------------------ */

export function hexToRgba(color, alpha) {
  const hex = String(color || "").trim();
  if (hex.startsWith("rgb")) {
    const parts = hex.replace(/rgba?\(|\)/g, "").split(",").map((p) => parseFloat(p));
    if (parts.length >= 3) return `rgba(${parts[0]}, ${parts[1]}, ${parts[2]}, ${alpha})`;
    return hex;
  }
  const match = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex);
  if (!match) return hex;
  let value = match[1];
  if (value.length === 3) value = value.split("").map((c) => c + c).join("");
  const num = parseInt(value, 16);
  const r = (num >> 16) & 255;
  const g = (num >> 8) & 255;
  const b = num & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function resolveColor(color, fallback) {
  if (!color) return fallback;
  return blend(color, palette());
}

function blend(color, colors) {
  /* A theme can remap a semantic colour; fall back to the literal token. */
  if (color && color.startsWith("var(")) {
    return cssVar(color.slice(4, -1).trim(), colors.accent);
  }
  return color || colors.accent;
}

function fmtTimeTick(seconds) {
  const date = new Date(seconds * 1000);
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  if (date.getSeconds() === 0 && date.getHours() === 0) {
    return `${date.getMonth() + 1}/${date.getDate()}`;
  }
  const ss = String(date.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

/** Re-draw every visible sparkline after a resize or theme change. */
export function redrawSparklines() {
  document.querySelectorAll("canvas[data-spark]").forEach((canvas) => {
    if (!canvas.__hfmSparkData) return;
    sparkline(canvas, canvas.__hfmSparkData, canvas.__hfmSparkOpts || {});
  });
}

/* A theme switch repaints every chart without a page reload. */
if (typeof document !== "undefined") {
  document.addEventListener("hfm:theme", () => refreshAllThemes());
}

export function destroyAll() {
  for (const entry of Array.from(charts)) {
    try {
      if (entry.observer) entry.observer.disconnect();
      entry.plot.destroy();
    } catch (err) {
      /* already gone */
    }
  }
  charts.clear();
}
