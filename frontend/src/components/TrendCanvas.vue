<script setup lang="ts">
/**
 * 原生 Canvas 趋势图（不使用 Qt MiniChart / 图表库）：
 *  - 数据来自 store 的趋势环形缓冲：每 tag 最多 3600 点，显示时保留极值抽取到约 600 点；
 *  - 只累积与当前设备代次 + 来源 + measurement revision 匹配的有限测量值；
 *  - 设备换代/来源变化清空全部；测量 revision 变化保留未改定义 tag、移除被删除/改定义 tag；
 *  - 图例可点击显隐；支持滚轮缩放、拖拽平移、恢复默认视野；仅显示，不回写测量/反馈。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  RATIO_TREND_COLOR,
  TREND_CAPACITY,
  TREND_DISPLAY_POINTS,
  trendRevision,
  trendSeriesList,
  type TrendPoint,
  type TrendSeries,
} from '../store';
import { formatNumber, formatReading } from '../format';
import { timeTicks, MINUTE } from '../watchHistory';
import { clockText, desk, displayName, showPage, specsByTag } from '../workspace';

const canvasRef = ref<HTMLCanvasElement | null>(null);
const hiddenTags = ref<Set<string>>(new Set());
const view = ref<{ tMin: number; tMax: number } | null>(null);

const search = ref('');
const hover = ref('');
const probe = ref<{ ratio: number; width: number } | null>(null);

interface TrendLegendItem {
  series: TrendSeries;
  name: string;
  visible: boolean;
  latest: number | null;
  points: number;
}

const legend = computed<TrendLegendItem[]>(() => {
  // 读取 trendRevision 以建立响应依赖；series 本身非深度响应式。
  void trendRevision.value;
  return trendSeriesList().map((series) => ({
    series,
    name: displayName(series.tag),
    visible: !hiddenTags.value.has(series.tag),
    latest: series.points.length ? series.points[series.points.length - 1].v : null,
    points: series.points.length,
  }));
});

const visibleLegend = computed(() => legend.value.filter((item) => item.visible));
const seriesSignature = computed(() => legend.value.map((item) => item.series.tag).join('|'));
const hasAnySeries = computed(() => legend.value.length > 0);
const hasVisibleSeries = computed(() => visibleLegend.value.length > 0);

const visibleCountText = computed(() => `可见 ${visibleLegend.value.length}/${legend.value.length} 条曲线`);
const matching = computed(() => {
  const pattern = search.value.toLowerCase().trim();
  return pattern ? legend.value.filter(({ name, series }) =>
    [name, series.tag, series.feature].some(text => text.toLowerCase().includes(pattern)),
  ) : legend.value;
});

function showOnly(tag: string): void {
  hiddenTags.value = new Set(legend.value.map(item => item.series.tag).filter(key => key !== tag));
}

function showAll(): void {
  hiddenTags.value = new Set();
}

function toggleHidden(tag: string): void {
  const next = new Set(hiddenTags.value);
  if (next.has(tag)) next.delete(tag);
  else next.add(tag);
  hiddenTags.value = next;
}

/* ── 视野与极值抽取 ───────────────────────────────────── */

interface Domain {
  tMin: number;
  tMax: number;
  t0: number;
}

function fullDomain(): Domain {
  let t0 = Infinity;
  let tLast = -Infinity;
  // trendSeriesList 按浏览器接收时间追加。无须为了求视野而扫描每条曲线的全部点。
  for (const { points } of trendSeriesList()) {
    if (!points.length) continue;
    t0 = Math.min(t0, points[0].t);
    tLast = Math.max(tLast, points[points.length - 1].t);
  }
  if (!Number.isFinite(t0)) return { tMin: 0, tMax: 1000, t0: 0 };
  return { tMin: t0, tMax: Math.max(tLast, t0 + 1000), t0 };
}

function effectiveView(): Domain {
  const full = fullDomain();
  const current = view.value;
  if (!current) return full;
  const tMin = Math.max(full.tMin, current.tMin);
  const tMax = Math.min(full.tMax, current.tMax);
  if (tMax > tMin) return { tMin, tMax, t0: full.t0 };
  return full;
}

const viewMeta = computed(() => {
  if (!hasAnySeries.value) return '等待数据';
  const { tMin, tMax, t0 } = effectiveView();
  if (tMax - tMin >= MINUTE) return (view.value ? '视野 ' : '全段 ') + clockText(tMin, true) + ' – ' + clockText(tMax, true);
  return (view.value ? '视野 ' : '全段 ') + formatNumber((tMin - t0) / 1000, 3) + '–' + formatNumber((tMax - t0) / 1000, 3) + ' s';
});

// 横轴为本地接收时间。以最近的同一帧对齐图例，缺失测量留空，不做插值。
const sample = computed(() => {
  if (!probe.value || desk.tool !== 'trends') return null;
  const { tMin, tMax, t0 } = effectiveView();
  const t = tMin + probe.value.ratio * (tMax - tMin);
  const values = new Map<string, TrendPoint>();
  let near: TrendPoint | undefined;
  for (const { series } of visibleLegend.value) {
    const points = series.points;
    let lo = 0, hi = points.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (points[mid].t < t) lo = mid + 1;
      else hi = mid;
    }
    const a = points[lo - 1], b = points[lo];
    const point = !a || (b && b.t - t < t - a.t) ? b : a;
    if (!point || point.t < tMin || point.t > tMax) continue;
    values.set(series.tag, point);
    if (!near || Math.abs(point.t - t) < Math.abs(near.t - t)) near = point;
  }
  if (!near || Math.abs(near.t - t) > 12 * (tMax - tMin) / probe.value.width) return null;
  const time = tMax - tMin >= MINUTE ? clockText(near.t, true) : formatNumber((near.t - t0) / 1000, 3) + ' s';
  return { values, seq: near.seq, ratio: (near.t - tMin) / (tMax - tMin), time };
});

function displayedValue(item: TrendLegendItem): string {
  const frame = sample.value;
  const point = frame?.values.get(item.series.tag);
  const value = frame ? (point?.seq === frame.seq ? point.v : null) : item.latest;
  return value == null ? '—' : formatReading(value, item.series.feature);
}

/**
 * 极值保留抽取：首尾保留，中间按桶保留最小/最大点（按原始时间顺序），输出 ≤ maxPoints。
 * 仅用于显示，绝不回写趋势缓冲/测量/反馈。
 */
function decimateTrend(points: TrendPoint[], maxPoints: number): TrendPoint[] {
  if (points.length <= maxPoints || maxPoints < 4) return points;
  const bucketCount = Math.max(1, Math.floor(maxPoints / 2) - 1);
  const innerCount = points.length - 2;
  const out: TrendPoint[] = [points[0]];
  for (let b = 0; b < bucketCount; b += 1) {
    const start = 1 + Math.floor((b * innerCount) / bucketCount);
    const end = Math.min(points.length - 1, 1 + Math.floor(((b + 1) * innerCount) / bucketCount));
    if (end <= start) continue;
    let minIndex = start;
    let maxIndex = start;
    for (let i = start + 1; i < end; i += 1) {
      if (points[i].v < points[minIndex].v) minIndex = i;
      if (points[i].v > points[maxIndex].v) maxIndex = i;
    }
    if (minIndex === maxIndex) {
      out.push(points[minIndex]);
    } else if (minIndex < maxIndex) {
      out.push(points[minIndex]);
      out.push(points[maxIndex]);
    } else {
      out.push(points[maxIndex]);
      out.push(points[minIndex]);
    }
  }
  out.push(points[points.length - 1]);
  if (out.length > maxPoints) out.length = maxPoints;
  return out;
}

/* ── Canvas 绘制 ──────────────────────────────────────── */

const PAD_L = 58;
const PAD_R = 18;
const PAD_T = 24;
const PAD_B = 36;
const AXIS_FONT = '11px "Cascadia Code", Consolas, "SFMono-Regular", monospace';

let resizeObserver: ResizeObserver | null = null;
let rafId = 0;

function scheduleDraw(): void {
  if (rafId !== 0 || desk.tool !== 'trends') return;
  rafId = window.requestAnimationFrame(() => {
    rafId = 0;
    draw();
  });
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

function draw(): void {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const cssW = Math.max(140, Math.round(rect.width));
  const cssH = Math.max(140, Math.round(rect.height));
  const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
  const targetW = Math.round(cssW * dpr);
  const targetH = Math.round(cssH * dpr);
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const bg = ctx.createLinearGradient(0, 0, 0, cssH);
  bg.addColorStop(0, '#202226');
  bg.addColorStop(1, '#181a1d');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, cssW, cssH);

  const padL = PAD_L;
  const padT = PAD_T;
  const plotW = Math.max(20, cssW - PAD_L - PAD_R);
  const plotH = Math.max(20, cssH - PAD_T - PAD_B);

  const domain = effectiveView();
  const visible = visibleLegend.value.map(({ series }) => ({
    series,
    points: view.value ? series.points.filter(p => p.t >= domain.tMin && p.t <= domain.tMax) : series.points,
  }));

  // 可见曲线在当前视野内的值域
  let yMin = Infinity;
  let yMax = -Infinity;
  let finiteCount = 0;
  for (const item of visible) {
    for (const point of item.points) {
      finiteCount += 1;
      if (point.v < yMin) yMin = point.v;
      if (point.v > yMax) yMax = point.v;
    }
  }
  const hasFinite = finiteCount > 0;
  if (!hasFinite) {
    yMin = -1;
    yMax = 1;
  } else if (yMin === yMax) {
    const delta = Math.max(Math.abs(yMin) * 0.1, 1);
    yMin -= delta;
    yMax += delta;
  } else {
    const padding = (yMax - yMin) * 0.08;
    yMin -= padding;
    yMax += padding;
  }

  // 网格
  ctx.lineWidth = 1;
  ctx.font = AXIS_FONT;
  const span = domain.tMax - domain.tMin;
  const useClock = span >= MINUTE;
  const ticks = useClock ? timeTicks(domain.tMin, domain.tMax, plotW) :
    Array.from({ length: 6 }, (_, i) => domain.tMin + i * span / 5);
  for (const t of ticks) {
    const ratio = (t - domain.tMin) / span;
    const x = Math.round(padL + ratio * plotW) + 0.5;
    ctx.strokeStyle = 'rgba(168, 180, 194, 0.14)';
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
    ctx.fillStyle = '#a4abb4';
    ctx.textAlign = x < padL + 28 ? 'left' : x > padL + plotW - 28 ? 'right' : 'center';
    ctx.textBaseline = 'top';
    const label = useClock ? clockText(t, span <= 10 * MINUTE) : formatNumber((t - domain.t0) / 1000, span < 1000 ? 4 : 2) + ' s';
    ctx.fillText(label, x, padT + plotH + 8);
  }
  const yTicks = 4;
  for (let i = 0; i <= yTicks; i += 1) {
    const ratio = i / yTicks;
    const y = Math.round(padT + ratio * plotH) + 0.5;
    ctx.strokeStyle = i === 0 || i === yTicks ? 'rgba(148, 180, 214, 0.22)' : 'rgba(148, 180, 214, 0.09)';
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    const value = yMax - ratio * (yMax - yMin);
    ctx.fillStyle = '#a4abb4';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText(formatNumber(value, 4), padL - 8, y);
  }
  ctx.strokeStyle = 'rgba(148, 180, 214, 0.30)';
  ctx.strokeRect(padL + 0.5, padT + 0.5, plotW - 1, plotH - 1);
  ctx.fillStyle = '#a4abb4';
  ctx.textAlign = 'right';
  ctx.textBaseline = 'bottom';
  ctx.fillText(useClock ? '本地接收时间' : '相对时间 / s（本地接收）', padL + plotW, padT - 4);

  if (!hasVisibleSeries.value || !hasFinite) {
    if (hasVisibleSeries.value) {
      ctx.fillStyle = '#b3bdc8';
      ctx.textAlign = 'center';
      ctx.fillText('视野内暂无样本，请复位视野', padL + plotW / 2, padT + plotH / 2);
    }
    return;
  }

  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();

  const highlight = visible.some(item => item.series.tag === hover.value);
  for (const item of visible) {
    const series = item.series;
    const points = decimateTrend(item.points, TREND_DISPLAY_POINTS);
    if (points.length === 0) continue;
    const color = series.color || RATIO_TREND_COLOR;
    const ratio = series.feature.trim().toLowerCase() === 'ratio';
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.globalAlpha = highlight && hover.value !== series.tag ? 0.22 : 1;
    ctx.lineWidth = highlight && hover.value === series.tag ? 2.3 : 1.6;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.setLineDash(ratio ? [6, 4] : []);
    ctx.beginPath();
    let drawing = false;
    let lastX = 0;
    let lastY = 0;
    let count = 0;
    for (const point of points) {
      const x = padL + ((point.t - domain.tMin) / (domain.tMax - domain.tMin)) * plotW;
      const y = padT + (1 - (point.v - yMin) / (yMax - yMin)) * plotH;
      if (!drawing) {
        ctx.moveTo(x, y);
        drawing = true;
      } else {
        ctx.lineTo(x, y);
      }
      lastX = x;
      lastY = y;
      count += 1;
    }
    ctx.stroke();
    ctx.setLineDash([]);
    if (count === 1) {
      ctx.beginPath();
      ctx.arc(lastX, lastY, 2.8, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (sample.value) {
    const x = padL + sample.value.ratio * plotW;
    ctx.globalAlpha = 1;
    ctx.lineWidth = 1;
    ctx.strokeStyle = '#f39961';
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
  }
  ctx.restore();
}

/* ── 缩放 / 平移 ──────────────────────────────────────── */

let gesture: {
  originX: number;
  origTMin: number;
  origTMax: number;
  fullMin: number;
  fullMax: number;
  moved: boolean;
} | null = null;

function canvasPoint(event: PointerEvent | WheelEvent): { px: number; py: number } | null {
  const canvas = canvasRef.value;
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  return { px: event.clientX - rect.left, py: event.clientY - rect.top };
}

function onPointerDown(event: PointerEvent): void {
  if (event.button !== 0) return;
  probe.value = null;
  const point = canvasPoint(event);
  const canvas = canvasRef.value;
  if (!point || !canvas) return;
  const full = fullDomain();
  const current = effectiveView();
  gesture = {
    originX: point.px,
    origTMin: current.tMin,
    origTMax: current.tMax,
    fullMin: full.tMin,
    fullMax: full.tMax,
    moved: false,
  };
  try {
    canvas.setPointerCapture(event.pointerId);
  } catch {
    /* ignore */
  }
  event.preventDefault();
}

function onPointerMove(event: PointerEvent): void {
  const point = canvasPoint(event);
  const canvas = canvasRef.value;
  if (!point || !canvas) return;
  const plotW = Math.max(20, Math.round(canvas.getBoundingClientRect().width) - PAD_L - PAD_R);
  if (!gesture) {
    const ratio = (point.px - PAD_L) / plotW;
    probe.value = ratio >= 0 && ratio <= 1 ? { ratio, width: plotW } : null;
    return;
  }
  const dx = point.px - gesture.originX;
  if (!gesture.moved && Math.abs(dx) < 3) return;
  gesture.moved = true;
  const fullSpan = gesture.fullMax - gesture.fullMin;
  const span = gesture.origTMax - gesture.origTMin;
  if (!(span > 0) || span >= fullSpan - 1e-9) return;
  const delta = -(dx / plotW) * span;
  let tMin = gesture.origTMin + delta;
  let tMax = gesture.origTMax + delta;
  if (tMin < gesture.fullMin) {
    tMin = gesture.fullMin;
    tMax = gesture.fullMin + span;
  }
  if (tMax > gesture.fullMax) {
    tMax = gesture.fullMax;
    tMin = gesture.fullMax - span;
  }
  if (tMax > tMin) view.value = { tMin, tMax };
  event.preventDefault();
}

function onPointerUp(event: PointerEvent): void {
  if (!gesture) return;
  gesture = null;
  event.preventDefault();
  scheduleDraw();
}

function onPointerCancel(): void {
  gesture = null;
}

function onWheel(event: WheelEvent): void {
  const point = canvasPoint(event);
  const canvas = canvasRef.value;
  if (!point || !canvas) return;
  const full = fullDomain();
  const fullSpan = full.tMax - full.tMin;
  if (!(fullSpan > 0)) return;
  event.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const plotW = Math.max(20, Math.round(rect.width) - PAD_L - PAD_R);
  const ratio = clamp((point.px - PAD_L) / plotW, 0, 1);
  const current = effectiveView();
  const factor = event.deltaY > 0 ? 1.2 : 1 / 1.2;
  const minSpan = Math.max(fullSpan / 400, 1);
  const span = clamp((current.tMax - current.tMin) * factor, minSpan, fullSpan);
  if (span >= fullSpan * 0.999) {
    view.value = null;
    scheduleDraw();
    return;
  }
  const cursor = current.tMin + ratio * (current.tMax - current.tMin);
  let tMin = cursor - ratio * span;
  let tMax = tMin + span;
  if (tMin < full.tMin) {
    tMin = full.tMin;
    tMax = tMin + span;
  }
  if (tMax > full.tMax) {
    tMax = full.tMax;
    tMin = tMax - span;
  }
  view.value = { tMin, tMax };
  scheduleDraw();
}

function onResetView(): void {
  view.value = null;
  gesture = null;
  scheduleDraw();
}

watch(
  () => [desk.tool, trendRevision.value, hiddenTags.value, view.value, hover.value, probe.value],
  () => scheduleDraw(),
  { flush: 'post' },
);

// 曲线集合变化（设备换代/测量 revision 清理/首次出现）时重置视野。
watch(seriesSignature, () => {
  view.value = null;
  const present = new Set(legend.value.map(item => item.series.tag));
  hiddenTags.value = new Set([...hiddenTags.value].filter(tag => present.has(tag)));
});

watch(() => desk.tool, () => {
  probe.value = null;
  hover.value = '';
  gesture = null;
});

onMounted(() => {
  const canvas = canvasRef.value;
  if (canvas && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => scheduleDraw());
    resizeObserver.observe(canvas);
  }
  scheduleDraw();
});

onBeforeUnmount(() => {
  gesture = null;
  if (resizeObserver) {
    resizeObserver.disconnect();
    resizeObserver = null;
  }
  if (rafId !== 0) {
    window.cancelAnimationFrame(rafId);
    rafId = 0;
  }
});
</script>

<template>
  <section class="tools-grid trend-board" data-testid="trend-panel" aria-label="多路趋势">
    <article class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>测量趋势</h2>
        <span class="mono" data-testid="trend-view-meta">{{ viewMeta }}</span>
        <span class="grow"></span>
        <span v-if="sample" class="mono focus-id" data-testid="trend-frame">#{{ sample.seq }} · {{ sample.time }}</span>
        <span v-else class="quiet">滚轮缩放 · 拖动平移 · 悬停读数</span>
        <button class="key" data-testid="trend-reset-view" @click="onResetView">复位视野</button>
      </header>
      <div class="trend-stage">
        <canvas
          ref="canvasRef"
          class="trend-canvas"
          data-testid="trend-canvas"
          role="img"
          aria-label="测量值随时间变化趋势图：每 tag 一条曲线，使用固定通道色；点击图例可显隐"
          @pointerdown="onPointerDown"
          @pointermove="onPointerMove"
          @pointerup="onPointerUp"
          @pointercancel="onPointerCancel"
          @pointerleave="probe = null"
          @wheel="onWheel"
        ></canvas>
        <div v-if="!hasAnySeries" class="trend-empty" data-testid="trend-empty" role="status">
          <strong>尚无趋势数据</strong><p>等待当前设备和测量版本的有效读数。</p>
        </div>
        <div v-else-if="!hasVisibleSeries" class="trend-empty" data-testid="trend-all-hidden" role="status">
          <strong>已隐藏全部曲线</strong><button class="key" @click="showAll">显示全部</button>
        </div>
      </div>
      <footer class="pane-foot">
        <span>实线 · 电压 V</span><span>虚线 · 比值</span>
        <span class="grow"></span>
        <span>每路保留最新 {{ TREND_CAPACITY }} 个有效点 · 刷新即清空</span>
      </footer>
    </article>
    <aside class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>测量通道</h2>
        <span class="quiet" data-testid="trend-visible-count">{{ visibleCountText }}</span>
        <span class="grow"></span>
        <button class="inline-key" data-testid="trend-show-all" :disabled="!hiddenTags.size" @click="showAll">全部显示</button>
      </header>
      <div class="task-search">
        <input v-model="search" type="search" class="input" placeholder="查找名称、标签或特征" aria-label="查找趋势曲线" />
      </div>
      <div class="curve-head"><span>名称 / 标签</span><span class="grow"></span><span>{{ sample ? '光标帧读数' : '最新有效值' }}</span><span>操作</span></div>
      <div class="scroll-pane curves" data-testid="trend-legend" aria-label="趋势图例">
        <div v-for="item in matching" :key="item.series.tag" class="curve-row"
          @mouseenter="hover = item.series.tag" @mouseleave="hover = ''">
          <button type="button" class="curve-switch" :class="{ 'is-hidden': !item.visible }"
            :data-testid="`trend-legend-${item.series.tag}`"
            :data-tag="item.series.tag"
            :data-color="item.series.color"
            :data-visible="item.visible ? 'true' : 'false'"
            :data-points="item.points"
            :data-latest-value="item.latest ?? ''"
            :aria-pressed="item.visible"
            :title="`点击${item.visible ? '隐藏' : '显示'} ${item.name}（${item.series.tag}）曲线`"
            @click="toggleHidden(item.series.tag)"
      >
            <i :style="{ backgroundColor: item.series.color }" aria-hidden="true"></i>
            <span class="curve-name">{{ item.name }}
              <small>{{ item.name !== item.series.tag ? item.series.tag + ' · ' : '' }}{{ item.series.feature }} · {{ item.points }} 点</small>
            </span>
            <span class="mono">{{ displayedValue(item) }}</span>
          </button>
          <button class="inline-key" :data-testid="'trend-only-' + item.series.tag"
            :aria-label="'只看 ' + item.name" @click="showOnly(item.series.tag)">只看</button>
          <button class="inline-key" :data-testid="'trend-locate-' + item.series.tag"
            :aria-label="'定位 ' + item.name" :disabled="!specsByTag.has(item.series.tag)" @click="showPage('scope', true, item.series.tag)">定位</button>
        </div>
        <p v-if="!legend.length" class="empty-note" data-testid="trend-legend-empty">暂无曲线</p>
        <p v-else-if="!matching.length" class="empty-note">没有匹配的曲线</p>
      </div>
      <footer class="pane-foot">点行切换显隐，悬停突出对应曲线。光标只比较同一帧的测量。</footer>
    </aside>
  </section>
</template>
