<script setup lang="ts">
/**
 * 单路测量历史图（原生 Canvas）。
 * 只负责绘制与指针交互：均值线、min–max 包络、±1σ 带、按 Worker 分段的设定值目标线、
 * 反馈状态带、设备故障区间/标记、定义与分段断线、缺口/无效区间、共享游标与拖拽选区。
 * 视野缩放/平移由父级统一裁决（所有图共享同一 x 轴），本组件只发出请求。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type {
  DeviceEvent,
  FeedbackInterval,
  HistoryPoint,
  SeriesItem,
  TimeSelection,
  ZoomRequest,
} from './types';
import {
  boundariesBetween,
  buildRuns,
  deviceMarks,
  faultSpans,
  feedbackForTag,
  gapKindsFromFlags,
  groupGaps,
  pointAt,
} from './data';
import {
  feedbackStatusInfo,
  fmtAxisTick,
  fmtTime,
  formatAxisValue,
  formatNumber,
  gapKindLabel,
  isoUtc,
  parseTime,
} from './format';

const props = defineProps<{
  item: SeriesItem;
  feedback: FeedbackInterval[];
  deviceEvents: DeviceEvent[];
  workerOrder: string[];
  colorIndex: number;
  viewFrom: number;
  viewTo: number;
  cursorTime: number | null;
  pinned: boolean;
  selection: TimeSelection | null;
  theme: 'light' | 'dark';
  latestCommittedMs: number | null;
}>();

const emit = defineEmits<{
  (event: 'hover', at: number | null): void;
  (event: 'pick', at: number): void;
  (event: 'select', range: TimeSelection): void;
  (event: 'zoom', request: ZoomRequest): void;
  (event: 'pan', deltaMs: number): void;
}>();

const H = 240;
const MIN_SELECT_MS = 1000;

const root = ref<HTMLDivElement | null>(null);
const canvas = ref<HTMLCanvasElement | null>(null);
const width = ref(640);
const geometry = ref({ left: 62, right: 600, top: 20, bottom: 160 });
const localHover = ref<number | null>(null);
const dragging = ref(false);
const dragMode = ref<'select' | 'pan' | null>(null);

let drag: {
  mode: 'select' | 'pan';
  startX: number;
  startTime: number;
  moved: boolean;
  startFrom: number;
  startTo: number;
  currentX: number;
} | null = null;
let raf = 0;
let resizeObserver: ResizeObserver | null = null;

interface Palette {
  text: string;
  muted: string;
  grid: string;
  axis: string;
  plotBg: string;
  bg: string;
  cursor: string;
  selectionFill: string;
  selectionStroke: string;
  tags: string[];
  workers: string[];
  ok: string;
  warn: string;
  danger: string;
  info: string;
}

let palette: Palette | null = null;

function readVar(name: string, fallback: string): string {
  const el = root.value;
  if (!el) return fallback;
  try {
    const value = getComputedStyle(el).getPropertyValue(name).trim();
    return value || fallback;
  } catch {
    return fallback;
  }
}

function loadPalette(): Palette {
  const tags: string[] = [];
  for (let i = 0; i < 8; i += 1) tags.push(readVar(`--h-tag-${i}`, '#2563eb'));
  const workers: string[] = [];
  for (let i = 0; i < 6; i += 1) workers.push(readVar(`--h-target-${i}`, '#b45309'));
  return {
    text: readVar('--h-text', '#202225'),
    muted: readVar('--h-muted', '#656865'),
    grid: readVar('--h-grid', '#1c23251f'),
    axis: readVar('--h-axis', '#656865'),
    plotBg: readVar('--h-plot-bg', '#f3f2ee'),
    bg: readVar('--h-bg', '#e9e8e3'),
    cursor: readVar('--h-cursor', '#202225'),
    selectionFill: readVar('--h-selection-fill', '#335f9e22'),
    selectionStroke: readVar('--h-selection-stroke', '#335f9e'),
    tags,
    workers,
    ok: readVar('--h-ok', '#146d5c'),
    warn: readVar('--h-warn', '#8e5910'),
    danger: readVar('--h-danger', '#b12f22'),
    info: readVar('--h-info', '#335f9e'),
  };
}

const tagFeedback = computed(() => feedbackForTag(props.feedback, props.item.tag));

function overlapsView(entry: FeedbackInterval, from: number, to: number): boolean {
  const start = parseTime(entry.valid_from_utc);
  if (start === null) return false;
  const end = parseTime(entry.valid_to_utc);
  return start < to && (end === null || end > from);
}

const viewFeedback = computed(() =>
  tagFeedback.value.filter((entry) => overlapsView(entry, props.viewFrom, props.viewTo)),
);

const targetIntervals = computed(() =>
  viewFeedback.value.filter(
    (entry) =>
      typeof entry.preset_value === 'number' &&
      Number.isFinite(entry.preset_value) &&
      overlapsView(entry, props.viewFrom, props.viewTo),
  ),
);

const tagWorkerRows = computed(() => {
  const ids = new Set(tagFeedback.value.map((entry) => entry.worker_id));
  return [...ids].sort((a, b) => a.localeCompare(b)).slice(0, 4);
});

const gapGroups = computed(() => groupGaps(props.item.gaps, props.viewFrom, props.viewTo));

const faultMarks = computed(() =>
  deviceMarks(props.deviceEvents, props.viewFrom, props.viewTo).filter((mark) => !mark.recovery),
);

const recoveryMarks = computed(() =>
  deviceMarks(props.deviceEvents, props.viewFrom, props.viewTo).filter((mark) => mark.recovery),
);

const boundaryMarks = computed(() =>
  boundariesBetween(props.item.points, props.viewFrom, props.viewTo),
);

const visiblePoints = computed<HistoryPoint[]>(() => {
  const out: HistoryPoint[] = [];
  for (const point of props.item.points) {
    const start = parseTime(point.start_utc);
    const end = parseTime(point.end_utc);
    if (start === null || end === null) continue;
    if (end > props.viewFrom && start < props.viewTo) out.push(point);
  }
  return out;
});

const runCount = computed(() => {
  let count = 0;
  for (const run of buildRuns(props.item.points)) {
    if (
      run.some((point) => {
        const start = parseTime(point.start_utc);
        const end = parseTime(point.end_utc);
        return start !== null && end !== null && end > props.viewFrom && start < props.viewTo;
      })
    ) {
      count += 1;
    }
  }
  return count;
});

const mergedCount = computed(
  () => visiblePoints.value.filter((point) => (point.merged_count ?? 1) > 1).length,
);

const effectiveCursor = computed<number | null>(() => {
  if (props.pinned && props.cursorTime !== null) return props.cursorTime;
  return localHover.value ?? props.cursorTime;
});

const cursorPoint = computed<HistoryPoint | null>(() =>
  effectiveCursor.value !== null ? pointAt(props.item.points, effectiveCursor.value) : null,
);

const ariaLabel = computed(
  () =>
    `${props.item.name}（${props.item.tag}）历史统计图，显示 ${visiblePoints.value.length} 个统计点。` +
    '方向键移动游标，Shift 加方向键左右平移，加减号缩放，0 重置视野。',
);

function clamp(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

function timeToX(time: number, left: number, right: number): number {
  const span = Math.max(1, props.viewTo - props.viewFrom);
  return left + ((time - props.viewFrom) / span) * (right - left);
}

function xToTime(x: number, left: number, right: number): number {
  const span = props.viewTo - props.viewFrom;
  return props.viewFrom + clamp((x - left) / Math.max(1, right - left), 0, 1) * span;
}

function niceStep(raw: number): number {
  if (!Number.isFinite(raw) || raw <= 0) return 1;
  const exponent = Math.floor(Math.log10(raw));
  const fraction = raw / 10 ** exponent;
  const nice = fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 2.5 ? 2.5 : fraction <= 5 ? 5 : 10;
  return nice * 10 ** exponent;
}

function timeTicks(from: number, to: number, maxCount: number): number[] {
  const steps = [
    1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 900000, 1800000,
    3600000, 7200000, 10800000, 21600000, 43200000, 86400000, 2 * 86400000, 7 * 86400000,
    14 * 86400000, 30 * 86400000,
  ];
  const span = to - from;
  let step = steps[steps.length - 1];
  for (const candidate of steps) {
    if (span / candidate <= Math.max(2, maxCount)) {
      step = candidate;
      break;
    }
  }
  const tzOffset = -new Date(from).getTimezoneOffset() * 60000;
  const first = Math.ceil((from + tzOffset) / step) * step - tzOffset;
  const ticks: number[] = [];
  for (let tick = first; tick <= to + 1 && ticks.length < 40; tick += step) {
    if (tick >= from - 1) ticks.push(tick);
  }
  return ticks;
}

function roundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  radius: number,
): void {
  const r = Math.min(radius, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function draw(): void {
  const el = canvas.value;
  if (!el) return;
  const cssWidth = Math.max(320, Math.round(width.value));
  const dpr = Math.min(3, Math.max(1, window.devicePixelRatio || 1));
  if (el.width !== Math.round(cssWidth * dpr) || el.height !== Math.round(H * dpr)) {
    el.width = Math.round(cssWidth * dpr);
    el.height = Math.round(H * dpr);
  }
  el.style.width = `${cssWidth}px`;
  el.style.height = `${H}px`;
  const ctx = el.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssWidth, H);
  if (!palette) palette = loadPalette();
  const pal = palette;

  const rows = tagWorkerRows.value.length;
  const statusBlock = rows > 0 ? rows * 7 + 8 : 0;
  const plotLeft = 62;
  const plotRight = cssWidth - 16;
  const plotTop = 20;
  const plotBottom = H - 28 - statusBlock;
  const plotW = Math.max(10, plotRight - plotLeft);
  const plotH = Math.max(10, plotBottom - plotTop);
  geometry.value = { left: plotLeft, right: plotRight, top: plotTop, bottom: plotBottom };

  const viewFrom = props.viewFrom;
  const viewTo = props.viewTo;
  const span = Math.max(1, viewTo - viewFrom);
  const tx = (time: number): number => timeToX(time, plotLeft, plotRight);

  const points = visiblePoints.value;
  const targets = targetIntervals.value;

  // ---- Y 域：可见统计点（min/mean/max）与可见目标值 ----
  let lo = Infinity;
  let hi = -Infinity;
  for (const point of points) {
    for (const value of [point.min, point.mean, point.max]) {
      if (typeof value === 'number' && Number.isFinite(value)) {
        lo = Math.min(lo, value);
        hi = Math.max(hi, value);
      }
    }
  }
  for (const entry of targets) {
    const value = entry.preset_value;
    if (typeof value === 'number' && Number.isFinite(value)) {
      lo = Math.min(lo, value);
      hi = Math.max(hi, value);
    }
  }
  let yMin = 0;
  let yMax = 1;
  if (Number.isFinite(lo) && Number.isFinite(hi)) {
    if (hi - lo < 1e-9) {
      const pad = Math.max(Math.abs(hi) * 0.1, 0.1);
      yMin = lo - pad;
      yMax = hi + pad;
    } else {
      const pad = (hi - lo) * 0.08;
      yMin = lo - pad;
      yMax = hi + pad;
    }
  }
  const ty = (value: number): number => plotBottom - ((value - yMin) / (yMax - yMin)) * plotH;

  ctx.fillStyle = pal.plotBg;
  ctx.fillRect(plotLeft, plotTop, plotW, plotH);

  // ---- 网格与刻度 ----
  const yStep = niceStep((yMax - yMin) / 4);
  const yTicks: number[] = [];
  for (let value = Math.ceil(yMin / yStep) * yStep; value <= yMax + yStep * 1e-6; value += yStep) {
    yTicks.push(value);
  }
  ctx.lineWidth = 1;
  ctx.strokeStyle = pal.grid;
  ctx.beginPath();
  for (const value of yTicks) {
    const y = Math.round(ty(value)) + 0.5;
    ctx.moveTo(plotLeft, y);
    ctx.lineTo(plotRight, y);
  }
  const xTickCount = Math.max(3, Math.floor(plotW / 96));
  const xTicks = timeTicks(viewFrom, viewTo, xTickCount);
  for (const tick of xTicks) {
    const x = Math.round(tx(tick)) + 0.5;
    ctx.moveTo(x, plotTop);
    ctx.lineTo(x, plotBottom);
  }
  ctx.stroke();

  ctx.strokeStyle = pal.axis;
  ctx.globalAlpha = 0.5;
  ctx.beginPath();
  ctx.moveTo(plotLeft + 0.5, plotTop);
  ctx.lineTo(plotLeft + 0.5, plotBottom + 0.5);
  ctx.lineTo(plotRight, plotBottom + 0.5);
  ctx.stroke();
  ctx.globalAlpha = 1;

  ctx.font = '10px Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace';
  ctx.fillStyle = pal.muted;
  ctx.textAlign = 'right';
  ctx.textBaseline = 'middle';
  for (const value of yTicks) {
    const y = ty(value);
    if (y < plotTop - 2 || y > plotBottom + 2) continue;
    ctx.fillText(formatAxisValue(value, yStep), plotLeft - 8, y);
  }
  ctx.font = '10px "Segoe UI", "Microsoft YaHei UI", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  xTicks.forEach((tick, index) => {
    const x = tx(tick);
    const label = fmtAxisTick(tick, span, index === 0);
    const half = ctx.measureText(label).width / 2;
    ctx.fillText(label, clamp(x, plotLeft - 14 + half, plotRight + 14 - half), plotBottom + 7);
  });

  ctx.save();
  ctx.beginPath();
  ctx.rect(plotLeft, plotTop, plotW, plotH);
  ctx.clip();

  // ---- 设备故障区间 ----
  const spans = faultSpans(props.deviceEvents, viewFrom, viewTo);
  for (const fault of spans) {
    const x1 = tx(Math.max(fault.from, viewFrom));
    const x2 = tx(Math.min(fault.to, viewTo));
    if (x2 <= x1) continue;
    ctx.fillStyle = pal.danger;
    ctx.globalAlpha = 0.09;
    ctx.fillRect(x1, plotTop, x2 - x1, plotH);
  }
  ctx.globalAlpha = 1;

  // ---- 缺口图带（同一区间多种缺口合并） ----
  for (const group of gapGroups.value) {
    let x1 = tx(group.from);
    let x2 = tx(group.to);
    if (x2 - x1 < 3) {
      const cx = (x1 + x2) / 2;
      x1 = cx - 1.5;
      x2 = cx + 1.5;
    }
    const danger = group.kinds.includes('acquisition_interrupt');
    const info = !danger && group.kinds.some((kind) => kind === 'clock_jump' || kind === 'unknown_definition');
    ctx.fillStyle = danger ? pal.danger : info ? pal.info : pal.warn;
    ctx.globalAlpha = 0.13;
    ctx.fillRect(x1, plotTop, x2 - x1, plotH);
    ctx.globalAlpha = 0.55;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x1 + 0.5, plotTop);
    ctx.lineTo(x1 + 0.5, plotBottom);
    ctx.moveTo(x2 - 0.5, plotTop);
    ctx.lineTo(x2 - 0.5, plotBottom);
    ctx.strokeStyle = ctx.fillStyle;
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    if (x2 - x1 >= 72) {
      const label = group.kinds.map((kind) => gapKindLabel(kind)).join(' · ');
      ctx.font = '10px "Segoe UI", "Microsoft YaHei UI", sans-serif';
      const textWidth = ctx.measureText(label).width;
      const cx = clamp((x1 + x2) / 2, plotLeft + textWidth / 2 + 4, plotRight - textWidth / 2 - 4);
      const cy = (plotTop + plotBottom) / 2;
      ctx.fillStyle = pal.plotBg;
      ctx.globalAlpha = 0.82;
      roundedRect(ctx, cx - textWidth / 2 - 5, cy - 8, textWidth + 10, 16, 4);
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.fillStyle = danger ? pal.danger : info ? pal.info : pal.warn;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, cx, cy + 0.5);
    }
  }
  ctx.globalAlpha = 1;

  // ---- 无效/无样本区间底边标记 ----
  for (const point of points) {
    const start = parseTime(point.start_utc);
    const end = parseTime(point.end_utc);
    if (start === null || end === null) continue;
    const x1 = tx(Math.max(start, viewFrom));
    const x2 = tx(Math.min(end, viewTo));
    if (x2 <= x1 && point.mean === null) {
      // 极窄区间仍给出可见标记
    }
    const noValue = point.mean === null || point.valid_count <= 0;
    if (!noValue && !(point.invalid_count > 0)) continue;
    let left = x1;
    let right = x2;
    if (right - left < (noValue ? 3 : 2)) {
      const cx = (left + right) / 2;
      const half = (noValue ? 3 : 2) / 2;
      left = cx - half;
      right = cx + half;
    }
    ctx.fillStyle = noValue ? pal.danger : pal.warn;
    ctx.globalAlpha = noValue ? 0.85 : 0.7;
    ctx.fillRect(left, plotBottom - 3, Math.max(1, right - left), 3);
  }
  ctx.globalAlpha = 1;

  // ---- 按 Worker 分段的设定值目标线 ----
  ctx.font = '10px "Segoe UI", "Microsoft YaHei UI", sans-serif';
  for (const entry of targets) {
    const value = entry.preset_value;
    if (typeof value !== 'number') continue;
    const start = parseTime(entry.valid_from_utc);
    if (start === null) continue;
    const rawEnd = parseTime(entry.valid_to_utc);
    const end = rawEnd === null ? viewTo : Math.min(rawEnd, viewTo);
    const from = Math.max(start, viewFrom);
    if (end <= from) continue;
    const x1 = tx(from);
    const x2 = tx(end);
    const y = ty(value);
    const workerIndex = Math.max(0, props.workerOrder.indexOf(entry.worker_id));
    const color = pal.workers[workerIndex % pal.workers.length];
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.9;
    ctx.lineWidth = 1.4;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(x1, y + 0.5);
    ctx.lineTo(x2, y + 0.5);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    if (x2 - x1 >= 64) {
      const label = `${entry.worker_id} 目标 ${formatNumber(value)}`;
      const textWidth = ctx.measureText(label).width;
      let lx = x1 + 4;
      if (lx + textWidth + 6 > plotRight) lx = Math.max(plotLeft + 2, x2 - textWidth - 4);
      const ly = y - 13 < plotTop + 2 ? y + 3 : y - 13;
      ctx.fillStyle = pal.plotBg;
      ctx.globalAlpha = 0.85;
      ctx.fillRect(lx - 2, ly - 1, textWidth + 4, 12);
      ctx.globalAlpha = 1;
      ctx.fillStyle = color;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(label, lx, ly);
    }
  }

  // ---- 数据：信封、±1σ、均值线 ----
  const tagColor = pal.tags[props.colorIndex % pal.tags.length];
  const runs = buildRuns(props.item.points);
  for (const rawRun of runs) {
    const runVisible = rawRun.some((point) => {
      const start = parseTime(point.start_utc);
      const end = parseTime(point.end_utc);
      return start !== null && end !== null && end > viewFrom && start < viewTo;
    });
    if (!runVisible) continue;
    const run = rawRun.filter((point) => {
      const start = parseTime(point.start_utc);
      const end = parseTime(point.end_utc);
      if (start === null || end === null) return false;
      return end > viewFrom && start < viewTo;
    });
    if (!run.length) continue;

    const coords: { x: number; mean: number; min: number; max: number; std: number; point: HistoryPoint }[] = [];
    for (const point of run) {
      const mean = point.mean;
      const start = parseTime(point.start_utc);
      const end = parseTime(point.end_utc);
      if (mean === null || start === null || end === null) continue;
      const mid = (start + end) / 2;
      const min = typeof point.min === 'number' && Number.isFinite(point.min) ? point.min : mean;
      const max = typeof point.max === 'number' && Number.isFinite(point.max) ? point.max : mean;
      const std = typeof point.std === 'number' && Number.isFinite(point.std) && point.std > 0 ? point.std : 0;
      coords.push({ x: tx(mid), mean, min, max, std, point });
    }
    if (!coords.length) continue;

    if (coords.length === 1) {
      const c = coords[0];
      const gapPoint = c.point.gap_flags !== 0;
      const color = gapPoint ? pal.warn : tagColor;
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.globalAlpha = 0.9;
      ctx.beginPath();
      ctx.moveTo(c.x, ty(c.max));
      ctx.lineTo(c.x, ty(c.min));
      ctx.stroke();
      if (c.std > 0) {
        ctx.globalAlpha = 0.3;
        ctx.lineWidth = 5;
        ctx.beginPath();
        ctx.moveTo(c.x, ty(c.mean + c.std));
        ctx.lineTo(c.x, ty(c.mean - c.std));
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      const cy = ty(c.mean);
      ctx.fillStyle = color;
      ctx.strokeStyle = pal.plotBg;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      if (gapPoint) {
        const r = 4;
        ctx.moveTo(c.x, cy - r);
        ctx.lineTo(c.x + r, cy);
        ctx.lineTo(c.x, cy + r);
        ctx.lineTo(c.x - r, cy);
        ctx.closePath();
      } else {
        ctx.arc(c.x, cy, 3.2, 0, Math.PI * 2);
      }
      ctx.fill();
      if (gapPoint) ctx.stroke();
      continue;
    }

    // min–max 包络
    ctx.beginPath();
    coords.forEach((c, index) => {
      const y = ty(c.max);
      if (index === 0) ctx.moveTo(c.x, y);
      else ctx.lineTo(c.x, y);
    });
    for (let index = coords.length - 1; index >= 0; index -= 1) {
      const c = coords[index];
      ctx.lineTo(c.x, ty(c.min));
    }
    ctx.closePath();
    ctx.fillStyle = tagColor;
    ctx.globalAlpha = 0.13;
    ctx.fill();
    ctx.globalAlpha = 1;

    // ±1σ 带（仅在有方差的点上有厚度）
    if (coords.some((c) => c.std > 0)) {
      ctx.beginPath();
      coords.forEach((c, index) => {
        const y = ty(c.mean + c.std);
        if (index === 0) ctx.moveTo(c.x, y);
        else ctx.lineTo(c.x, y);
      });
      for (let index = coords.length - 1; index >= 0; index -= 1) {
        const c = coords[index];
        ctx.lineTo(c.x, ty(c.mean - c.std));
      }
      ctx.closePath();
      ctx.fillStyle = tagColor;
      ctx.globalAlpha = 0.22;
      ctx.fill();
      ctx.globalAlpha = 1;
    }

    // 均值线
    ctx.beginPath();
    coords.forEach((c, index) => {
      const y = ty(c.mean);
      if (index === 0) ctx.moveTo(c.x, y);
      else ctx.lineTo(c.x, y);
    });
    ctx.strokeStyle = tagColor;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.stroke();

    // 放大到原始统计点（每段点数不多）时显示均值点
    if (coords.length <= 80) {
      ctx.fillStyle = tagColor;
      ctx.strokeStyle = pal.plotBg;
      ctx.lineWidth = 1;
      for (const c of coords) {
        ctx.beginPath();
        ctx.arc(c.x, ty(c.mean), 2.1, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  // ---- 定义/分段边界 ----
  ctx.font = '10px "Segoe UI", "Microsoft YaHei UI", sans-serif';
  for (const mark of boundaryMarks.value) {
    const x = tx(clamp(mark.at, viewFrom, viewTo));
    const color = mark.kind === 'definition' ? pal.warn : pal.info;
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.85;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x + 0.5, plotTop);
    ctx.lineTo(x + 0.5, plotBottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    const label = mark.kind === 'definition' ? `定义 v${mark.label.replace(/^定义 v/, '')}` : '分段变化';
    ctx.font = '10px "Segoe UI", "Microsoft YaHei UI", sans-serif';
    const textWidth = ctx.measureText(label).width;
    let lx = x + 4;
    let align: CanvasTextAlign = 'left';
    if (lx + textWidth + 4 > plotRight) {
      lx = x - 4;
      align = 'right';
    }
    const ly = plotBottom - 14;
    ctx.fillStyle = pal.plotBg;
    ctx.globalAlpha = 0.85;
    ctx.fillRect(align === 'left' ? lx - 2 : lx - textWidth - 2, ly - 1, textWidth + 4, 12);
    ctx.globalAlpha = 1;
    ctx.fillStyle = color;
    ctx.textAlign = align;
    ctx.textBaseline = 'top';
    ctx.fillText(label, lx, ly);
  }

  // ---- 设备故障/恢复标记 ----
  const marks = deviceMarks(props.deviceEvents, viewFrom, viewTo);
  let markIndex = 0;
  for (const mark of marks) {
    const x = tx(mark.at);
    const color = mark.recovery ? pal.ok : pal.danger;
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.9;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(x + 0.5, plotTop);
    ctx.lineTo(x + 0.5, plotBottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    ctx.fillStyle = color;
    ctx.beginPath();
    if (mark.recovery) {
      ctx.arc(x, plotTop + 5, 3, 0, Math.PI * 2);
    } else {
      ctx.moveTo(x - 4, plotTop);
      ctx.lineTo(x + 4, plotTop);
      ctx.lineTo(x, plotTop + 7);
      ctx.closePath();
    }
    ctx.fill();
    if (!mark.recovery) {
      const label = '故障';
      const textWidth = ctx.measureText(label).width;
      let lx = x + 5;
      if (lx + textWidth + 4 > plotRight) lx = Math.max(plotLeft + 2, x - textWidth - 5);
      const ly = plotTop + 8 + (markIndex % 2) * 12;
      ctx.fillStyle = pal.plotBg;
      ctx.globalAlpha = 0.85;
      ctx.fillRect(lx - 2, ly - 1, textWidth + 4, 12);
      ctx.globalAlpha = 1;
      ctx.fillStyle = color;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(label, lx, ly);
      markIndex += 1;
    }
  }

  // ---- 拖拽中的选区预览 ----
  if (drag && drag.mode === 'select' && drag.moved) {
    const x1 = clamp(Math.min(drag.startX, drag.currentX), plotLeft, plotRight);
    const x2 = clamp(Math.max(drag.startX, drag.currentX), plotLeft, plotRight);
    ctx.fillStyle = pal.selectionStroke;
    ctx.globalAlpha = 0.14;
    ctx.fillRect(x1, plotTop, x2 - x1, plotH);
    ctx.globalAlpha = 0.9;
    ctx.strokeStyle = pal.selectionStroke;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(x1 + 0.5, plotTop + 0.5, x2 - x1 - 1, plotH - 1);
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
  }

  // ---- 已确认的选区 ----
  if (props.selection) {
    const x1 = clamp(tx(props.selection.from), plotLeft, plotRight);
    const x2 = clamp(tx(props.selection.to), plotLeft, plotRight);
    if (x2 > x1) {
      ctx.fillStyle = pal.selectionStroke;
      ctx.globalAlpha = 0.12;
      ctx.fillRect(x1, plotTop, x2 - x1, plotH);
      ctx.globalAlpha = 0.95;
      ctx.strokeStyle = pal.selectionStroke;
      ctx.lineWidth = 1.2;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.moveTo(x1 + 0.5, plotTop);
      ctx.lineTo(x1 + 0.5, plotBottom);
      ctx.moveTo(x2 - 0.5, plotTop);
      ctx.lineTo(x2 - 0.5, plotBottom);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
  }

  // ---- 游标（悬停 / 固定） ----
  const cursor = effectiveCursor.value;
  if (cursor !== null && cursor >= viewFrom && cursor <= viewTo) {
    const cx = tx(cursor);
    ctx.strokeStyle = pal.cursor;
    ctx.lineWidth = 1.1;
    ctx.globalAlpha = props.pinned ? 0.95 : 0.65;
    ctx.setLineDash(props.pinned ? [] : [3, 3]);
    ctx.beginPath();
    ctx.moveTo(cx + 0.5, plotTop);
    ctx.lineTo(cx + 0.5, plotBottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;

    const point = pointAt(props.item.points, cursor);
    if (point && point.mean !== null) {
      const start = parseTime(point.start_utc);
      const end = parseTime(point.end_utc);
      if (start !== null && end !== null) {
        const px = tx((start + end) / 2);
        const mean = point.mean;
        const min = typeof point.min === 'number' && Number.isFinite(point.min) ? point.min : mean;
        const max = typeof point.max === 'number' && Number.isFinite(point.max) ? point.max : mean;
        ctx.strokeStyle = tagColor;
        ctx.globalAlpha = 0.9;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(px, ty(max));
        ctx.lineTo(px, ty(min));
        ctx.stroke();
        ctx.fillStyle = tagColor;
        ctx.beginPath();
        ctx.arc(px, ty(max), 2.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.beginPath();
        ctx.arc(px, ty(min), 2.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.beginPath();
        ctx.arc(px, ty(mean), 4.2, 0, Math.PI * 2);
        ctx.fillStyle = tagColor;
        ctx.fill();
        ctx.strokeStyle = pal.plotBg;
        ctx.lineWidth = 1.8;
        ctx.stroke();
      }
    }
  }

  ctx.restore();

  // ---- 顶部游标时间标签（不裁剪，避免贴边被切） ----
  if (cursor !== null && cursor >= viewFrom && cursor <= viewTo) {
    const label = `${props.pinned ? '固定 ' : ''}${fmtTime(cursor)}`;
    ctx.font = '10px Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace';
    const textWidth = ctx.measureText(label).width;
    const cx = clamp(tx(cursor), plotLeft, plotRight);
    let lx = cx - textWidth / 2 - 5;
    lx = clamp(lx, plotLeft, plotRight - textWidth - 10);
    ctx.fillStyle = pal.cursor;
    ctx.globalAlpha = 0.92;
    roundedRect(ctx, lx, 3, textWidth + 10, 15, 4);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.fillStyle = pal.bg;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, lx + 5, 11);
  }

  // ---- 反馈状态带（每 Worker 一行） ----
  if (rows > 0) {
    ctx.font = '9px Consolas, "Cascadia Mono", "Microsoft YaHei UI", monospace';
    tagWorkerRows.value.forEach((workerId, rowIndex) => {
      const y = plotBottom + 28 + rowIndex * 7 + 3;
      ctx.fillStyle = pal.muted;
      ctx.globalAlpha = 0.16;
      ctx.fillRect(plotLeft, y, plotW, 4);
      ctx.globalAlpha = 1;
      ctx.fillStyle = pal.muted;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      ctx.fillText(workerId, plotLeft - 6, y + 2.5);
      for (const entry of tagFeedback.value) {
        if (entry.worker_id !== workerId) continue;
        const start = parseTime(entry.valid_from_utc);
        if (start === null) continue;
        const rawEnd = parseTime(entry.valid_to_utc);
        const end = rawEnd === null ? viewTo : rawEnd;
        const from = Math.max(start, viewFrom);
        const to = Math.min(end, viewTo);
        if (to <= from) continue;
        const status = feedbackStatusInfo(entry.status);
        ctx.fillStyle =
          status.tone === 'ok'
            ? pal.ok
            : status.tone === 'warn'
              ? pal.warn
              : status.tone === 'info'
                ? pal.info
                : pal.muted;
        ctx.globalAlpha = status.tone === 'idle' ? 0.5 : 0.9;
        ctx.fillRect(tx(from), y, Math.max(1.5, tx(to) - tx(from)), 4);
      }
      ctx.globalAlpha = 1;
    });
  }

  // ---- 空态文字 ----
  if (!points.length && !gapGroups.value.length && !targets.length) {
    ctx.font = '12px "Segoe UI", "Microsoft YaHei UI", sans-serif';
    ctx.fillStyle = pal.muted;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('此视图内没有已提交的统计点', plotLeft + plotW / 2, plotTop + plotH / 2);
  }
}

function schedule(): void {
  if (raf) return;
  raf = requestAnimationFrame(() => {
    raf = 0;
    draw();
  });
}

watch(
  () => [
    props.item,
    props.feedback,
    props.deviceEvents,
    props.workerOrder,
    props.viewFrom,
    props.viewTo,
    props.cursorTime,
    props.pinned,
    props.selection,
    props.theme,
    props.latestCommittedMs,
    props.colorIndex,
  ],
  schedule,
);

function localPoint(event: PointerEvent | WheelEvent): { x: number; y: number } {
  const el = canvas.value;
  if (!el) return { x: 0, y: 0 };
  const rect = el.getBoundingClientRect();
  return { x: event.clientX - rect.left, y: event.clientY - rect.top };
}

function focusChart(): void {
  if (root.value && document.activeElement !== root.value) root.value.focus({ preventScroll: true });
}

function onPointerDown(event: PointerEvent): void {
  if (event.button !== 0 && event.button !== 1) return;
  const { x, y } = localPoint(event);
  const g = geometry.value;
  if (x < g.left || x > g.right || y < g.top || y > g.bottom) return;
  focusChart();
  const panMode = event.button === 1 || event.shiftKey;
  drag = {
    mode: panMode ? 'pan' : 'select',
    startX: x,
    startTime: xToTime(x, g.left, g.right),
    moved: false,
    startFrom: props.viewFrom,
    startTo: props.viewTo,
    currentX: x,
  };
  dragging.value = true;
  dragMode.value = drag.mode;
  try {
    root.value?.setPointerCapture(event.pointerId);
  } catch {
    /* 某些环境不支持捕获；事件仍会冒泡到根节点 */
  }
  event.preventDefault();
  schedule();
}

function onPointerMove(event: PointerEvent): void {
  if (drag) {
    const { x } = localPoint(event);
    drag.currentX = x;
    if (Math.abs(x - drag.startX) > 4) drag.moved = true;
    schedule();
    return;
  }
  if (props.pinned) return;
  const { x, y } = localPoint(event);
  const g = geometry.value;
  if (x < g.left || x > g.right || y < g.top || y > g.bottom) {
    if (localHover.value !== null) {
      localHover.value = null;
      emit('hover', null);
      schedule();
    }
    return;
  }
  const at = xToTime(x, g.left, g.right);
  localHover.value = at;
  emit('hover', at);
  schedule();
}

function onPointerUp(event: PointerEvent): void {
  if (!drag) return;
  const active = drag;
  drag = null;
  dragging.value = false;
  dragMode.value = null;
  try {
    root.value?.releasePointerCapture(event.pointerId);
  } catch {
    /* ignore */
  }
  const { x } = localPoint(event);
  const g = geometry.value;
  if (active.mode === 'pan') {
    if (active.moved) {
      const plotW = Math.max(1, g.right - g.left);
      const delta = -((x - active.startX) / plotW) * (active.startTo - active.startFrom);
      localHover.value = null;
      if (!props.pinned) emit('hover', null);
      emit('pan', delta);
    }
    schedule();
    return;
  }
  if (active.moved) {
    const t1 = xToTime(active.startX, g.left, g.right);
    const t2 = xToTime(x, g.left, g.right);
    const from = Math.max(props.viewFrom, Math.min(t1, t2));
    const to = Math.min(props.viewTo, Math.max(t1, t2));
    localHover.value = null;
    if (!props.pinned) emit('hover', null);
    if (to - from >= MIN_SELECT_MS) emit('select', { from, to });
    schedule();
    return;
  }
  emit('pick', xToTime(x, g.left, g.right));
  schedule();
}

function onPointerCancel(): void {
  drag = null;
  dragging.value = false;
  dragMode.value = null;
  schedule();
}

function onPointerLeave(): void {
  if (drag) return;
  if (localHover.value !== null) {
    localHover.value = null;
    emit('hover', null);
    schedule();
  }
}

function onWheel(event: WheelEvent): void {
  event.preventDefault();
  if (!event.deltaY) return;
  const { x } = localPoint(event);
  const g = geometry.value;
  const anchor =
    x < g.left || x > g.right ? (props.viewFrom + props.viewTo) / 2 : xToTime(x, g.left, g.right);
  emit('zoom', { factor: event.deltaY < 0 ? 0.8 : 1.25, anchor });
}

onMounted(() => {
  palette = null;
  if (canvas.value) canvas.value.addEventListener('wheel', onWheel, { passive: false });
  if (root.value) {
    width.value = Math.max(320, Math.floor(root.value.clientWidth));
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver((entries) => {
        const entry = entries[0];
        if (!entry) return;
        const next = Math.max(320, Math.floor(entry.contentRect.width));
        if (next !== width.value) {
          width.value = next;
        }
        schedule();
      });
      resizeObserver.observe(root.value);
    }
  }
  schedule();
});

onBeforeUnmount(() => {
  if (raf) cancelAnimationFrame(raf);
  raf = 0;
  resizeObserver?.disconnect();
  resizeObserver = null;
  canvas.value?.removeEventListener('wheel', onWheel);
});

watch(
  () => props.theme,
  () => {
    palette = null;
    schedule();
  },
);

// 供模板使用的轻量只读提示（避免在模板里重复解析）。
const gapHint = computed(() => {
  const kinds = new Set<string>();
  for (const group of gapGroups.value) group.kinds.forEach((kind) => kinds.add(kind));
  for (const point of visiblePoints.value) gapKindsFromFlags(point.gap_flags).forEach((kind) => kinds.add(kind));
  return [...kinds].map((kind) => gapKindLabel(kind)).join('、');
});
</script>

<template>
  <div
    ref="root"
    class="h-chart"
    :class="{ 'is-dragging': dragging, 'is-panning': dragMode === 'pan', 'is-pinned': pinned }"
    tabindex="0"
    role="group"
    :aria-label="ariaLabel"
    :data-testid="'history-chart-' + item.tag"
    :data-tag="item.tag"
    :data-points="item.points.length"
    :data-visible-points="visiblePoints.length"
    :data-runs="runCount"
    :data-merged="mergedCount"
    :data-gaps="item.gaps.length"
    :data-gap-groups="gapGroups.length"
    :data-faults="faultMarks.length"
    :data-recoveries="recoveryMarks.length"
    :data-targets="targetIntervals.length"
    :data-boundaries="boundaryMarks.length"
    :data-cursor="effectiveCursor !== null ? isoUtc(effectiveCursor) : ''"
    :data-cursor-point="cursorPoint ? 'yes' : 'no'"
    :data-gap-hint="gapHint"
    :data-plot-left="geometry.left.toFixed(1)"
    :data-plot-right="geometry.right.toFixed(1)"
    :data-plot-top="geometry.top.toFixed(1)"
    :data-plot-bottom="geometry.bottom.toFixed(1)"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
    @pointerleave="onPointerLeave"
  >
    <canvas ref="canvas" aria-hidden="true"></canvas>
  </div>
</template>
