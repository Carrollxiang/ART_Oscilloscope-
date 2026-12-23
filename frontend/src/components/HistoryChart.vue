<script setup lang="ts">
/** 同一绘制方式用于表内概览、长趋势和分钟细节。缺失的时间段不连线。 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { clockText, desk } from '../workspace';
import { MINUTE, timeTicks, type PlotPoint } from '../watchHistory';

const props = defineProps<{
  points: readonly PlotPoint[];
  start: number;
  end: number;
  gap: number;
  label: string;
  styleType: 'spark' | 'long' | 'short' | 'mini';
  color?: string;
  range?: number;
  cursor?: number | null;
  empty?: string;
}>();
const emit = defineEmits<{ inspect: [point: PlotPoint | null]; pick: [point: PlotPoint] }>();
const canvas = ref<HTMLCanvasElement>();
let frame = 0;
let observer: ResizeObserver | null = null;
const margin = 57;

function nearest(e: MouseEvent): PlotPoint | null {
  const box = canvas.value?.getBoundingClientRect();
  if (!box || !props.points.length || box.width <= margin + 6) return null;
  const fraction = Math.min(1, Math.max(0, (e.clientX - box.left - margin) / (box.width - margin - 6)));
  const t = props.start + fraction * (props.end - props.start);
  const point = props.points.reduce((best, p) => Math.abs(p.t - t) < Math.abs(best.t - t) ? p : best);
  return Math.abs(point.t - t) <= Math.max(props.gap, 4 * (props.end - props.start) / box.width) ? point : null;
}

function inspect(e: MouseEvent) {
  if (props.styleType === 'spark') return;
  emit('inspect', nearest(e));
}

function pick(e: MouseEvent) {
  if (props.styleType !== 'long') return;
  const point = nearest(e);
  if (point) emit('pick', point);
}

function draw(): void {
  frame = 0;
  const el = canvas.value;
  if (!el) return;
  const w = el.clientWidth, h = el.clientHeight;
  const ctx = el.getContext('2d');
  if (!w || !h || !ctx) return;
  const dpr = window.devicePixelRatio || 1;
  if (el.width !== Math.round(w * dpr)) el.width = Math.round(w * dpr);
  if (el.height !== Math.round(h * dpr)) el.height = Math.round(h * dpr);
  ctx.setTransform(el.width / w, 0, 0, el.height / h, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const spark = props.styleType === 'spark', mini = props.styleType === 'mini';
  const compact = spark || mini;
  const points = props.points;
  const dark = desk.dark;
  const grid = dark ? '#ffffff1c' : '#1a1c1e19';
  const muted = dark ? '#b7bdc5' : '#626661';
  const zero = dark ? '#90b8fa' : '#3869ab';
  const ink = props.color || (dark ? '#5edabe' : '#0b7766');
  const left = spark ? 1 : margin, right = w - (spark ? 3 : 6);
  const top = spark ? 2 : 7, bottom = h - (spark ? 2 : mini ? 7 : 20);
  const span = Math.max(1, props.end - props.start);
  const x = (t: number) => left + (t - props.start) / span * (right - left);
  ctx.font = '11px Consolas, monospace';
  ctx.textBaseline = 'middle';
  if (points.length === 0) {
    ctx.fillStyle = muted;
    ctx.textAlign = 'center';
    ctx.fillText(props.empty ?? (spark ? '—' : '等待有效测量'), w / 2, h / 2);
    return;
  }
  // 缩略图以各自目标为中线。目标发生变化的分组留空，绝不回填最新目标。
  const offset = (point: PlotPoint, v: number) => spark ? v - (point.target ?? 0) : v;
  let lo = Infinity, hi = -Infinity;
  for (const point of points) {
    if (spark && point.target === null) continue;
    lo = Math.min(lo, offset(point, point.low));
    hi = Math.max(hi, offset(point, point.high));
    if (!spark && point.target !== null) {
      lo = Math.min(lo, point.target);
      hi = Math.max(hi, point.target);
    }
  }
  const base = props.range ?? 0.03;
  const factor = Number.isFinite(lo) ? Math.max(1, Math.ceil(Math.max(-lo, hi) / base)) : 1;
  if (spark) {
    lo = -base * factor;
    hi = base * factor;
  } else {
    const pad = Math.max(0.00005, Math.abs(hi) * 0.0001, (hi - lo) * 0.1);
    lo -= pad;
    hi += pad;
  }
  const y = (v: number) => bottom - (v - lo) / (hi - lo) * (bottom - top);
  function stroke(a: number, b: number, c: number, d: number, color: string) {
    if (!ctx) return;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, d); ctx.stroke();
  }
  if (spark) {
    stroke(0, y(0), w, y(0), grid);
  } else {
    const ticks = mini ? 1 : 3;
    ctx.fillStyle = muted;
    ctx.textAlign = 'right';
    const digits = Math.max(hi - lo < 0.02 ? 4 : 3, Math.ceil(-Math.log10((hi - lo) / ticks)));
    for (let i = 0; i <= ticks; ++i) {
      const v = lo + i / ticks * (hi - lo);
      stroke(left, y(v), right, y(v), grid);
      const text = Math.abs(v) >= 100 ? v.toPrecision(6) : v.toFixed(digits);
      ctx.fillText(text, left - 6, y(v), left - 7);
    }
    for (const t of timeTicks(props.start, props.end, right - left)) {
      stroke(x(t), top, x(t), bottom, grid);
      if (mini) continue;
      const label = clockText(t, span <= 10 * MINUTE);
      const half = ctx.measureText(label).width / 2;
      ctx.textAlign = 'center';
      ctx.fillText(label, Math.max(left, Math.min(right - half, x(t))), h - 7);
    }
  }
  ctx.save();
  ctx.beginPath(); ctx.rect(left - 1, 0, right - left + 4, h); ctx.clip();
  // 按相邻有效时间分段，整段的 min/max 色带保留瞬态尖峰。
  ctx.lineJoin = 'round';
  for (let i = 0; i < points.length;) {
    if (spark && points[i].target === null) { ++i; continue; }
    let j = i;
    while (j + 1 < points.length && points[j + 1].t - points[j].t <= props.gap &&
      (!spark || (points[j + 1].target !== null && points[j + 1].target === points[j].target))) j++;
    ctx.fillStyle = ink;
    ctx.globalAlpha = spark ? .38 : .24;
    ctx.beginPath();
    for (let k = i; k <= j; k++) ctx.lineTo(x(points[k].t), y(offset(points[k], points[k].high)));
    for (let k = j; k >= i; k--) ctx.lineTo(x(points[k].t), y(offset(points[k], points[k].low)));
    ctx.closePath(); ctx.fill();
    ctx.globalAlpha = 1;
    if (!spark) {
      ctx.setLineDash([4, 3]);
      for (let k = i; k <= j; k++) {
        const p = points[k];
        if (p.target === null || (k > i && points[k - 1].target === p.target)) continue;
        let to = k;
        while (to < j && points[to + 1].target === p.target) ++to;
        const x1 = x(p.t);
        stroke(x1, y(p.target), Math.max(x1 + 3, x(points[to].t)), y(p.target), zero);
      }
      ctx.setLineDash([]);
    }
    ctx.lineWidth = spark ? 1.2 : 1.55;
    ctx.strokeStyle = ink;
    ctx.beginPath();
    for (let k = i; k <= j; k++) {
      const p = points[k];
      ctx.lineTo(x(p.t), y(offset(p, p.v)));
    }
    ctx.stroke();
    if (i === j || j === points.length - 1) {
      const p = points[j];
      ctx.beginPath();
      ctx.arc(x(p.t), y(offset(p, p.v)), compact ? 2 : 2.6, 0, Math.PI * 2);
      ctx.fill();
    }
    i = j + 1;
  }
  if (props.cursor != null) {
    ctx.setLineDash([3, 3]);
    stroke(x(props.cursor), top, x(props.cursor), bottom, muted);
    ctx.setLineDash([]);
  }
  ctx.restore();
  if (spark && factor > 1) {
    ctx.fillStyle = muted; ctx.textAlign = 'left';
    ctx.fillText('×' + factor, 1, 6);
  }
}

function schedule() {
  if (!frame) frame = requestAnimationFrame(draw);
}

watch(() => [props.points, props.start, props.end, props.gap, props.color, props.range, props.cursor, props.empty, desk.dark], schedule);
onMounted(() => {
  observer = new ResizeObserver(schedule);
  if (canvas.value) observer.observe(canvas.value);
  schedule();
});
onBeforeUnmount(() => {
  observer?.disconnect();
  if (frame) cancelAnimationFrame(frame);
});
</script>

<template>
  <canvas
    ref="canvas"
    :class="['history-chart', 'history-' + styleType]"
    role="img"
    :aria-label="label"
    :data-points="points.length"
    :data-start="start"
    :data-end="end"
    @mousemove="inspect"
    @mouseleave="emit('inspect', null)"
    @click="pick"
  ></canvas>
</template>
