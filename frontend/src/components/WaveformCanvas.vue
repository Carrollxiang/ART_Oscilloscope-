<script setup lang="ts">
/**
 * 实时波形面板：原生 Canvas 2D 自绘（无图表库）。
 *  - 通道选择最多 4 路、至少 1 路，变化后重连 /api/stream?channels=...&points=1000&hz=10；
 *  - 只绘制与当前设备代次/来源匹配的 waveform 消息；value=null 处断开折线，绝不替换为 0；
 *  - 第二阶段：为标量测量绘制半透明窗口/边界/题注（颜色与测量行一致，Ratio 不画窗口）；
 *    选中仅高亮/临时显示通道，不改变视野；锁定窗口不可拖动，解锁后仅选中草稿行可拖动边界/整体，
 *    拖动中只显示“待提交”预览，松开后提交一次完整有效快照；支持滚轮缩放、拖动查区间、Shift 拖拽平移、定位与恢复视野。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  canonicalSpec,
  isRatioFeature,
  specsSignature,
} from '../drafts';
import {
  MAX_VISIBLE_CHANNELS,
  STREAM_HZ,
  STREAM_POINTS_PER_CHANNEL,
  activeSpecs,
  canEditSelectedWindow,
  commitWindowDrag,
  connectionInfo,
  currentFrameDurationMs,
  locateMeasurement,
  reconnectStream,
  resetWaveformView,
  scope,
  selectMeasurementTag,
  selectedSpec,
  setWaveformView,
  toggleChannel,
  toggleWindowEdit,
  waveformAgeMs,
  waveformDomain,
  waveformVisibleDomain,
} from '../store';
import { nearestSample, sampleRange } from '../voltageProbe';
import { desk, displayName, workers, selectActive, openTool } from '../workspace';
import type { MeasurementSpecDto } from '../types';
import {
  CHANNEL_COLORS,
  CHANNEL_COUNT,
  channelColor,
  channelLabel,
  describeDeviceState,
  deviceMayProduceFrames,
  formatAgeSeconds,
  formatClock,
  formatNumber,
  formatReading,
  sourceLabel,
  type Tone,
} from '../format';

const canvasRef = ref<HTMLCanvasElement | null>(null);

/* ── 通道选择 ─────────────────────────────────────────── */

function isSelected(ch: number): boolean {
  return scope.selectedChannels.includes(ch);
}
function isChannelDisabled(ch: number): boolean {
  if (isSelected(ch)) return scope.selectedChannels.length <= 1;
  return scope.selectedChannels.length >= MAX_VISIBLE_CHANNELS;
}
function channelTitle(ch: number): string {
  if (isSelected(ch)) {
    return scope.selectedChannels.length <= 1 ? '至少保留 1 路可见通道' : `点击隐藏 ${channelLabel(ch)}`;
  }
  return scope.selectedChannels.length >= MAX_VISIBLE_CHANNELS
    ? `最多显示 ${MAX_VISIBLE_CHANNELS} 路；先取消一路再选择`
    : `点击显示 ${channelLabel(ch)}`;
}
function onToggle(ch: number, event: Event): void {
  const input = event.target as HTMLInputElement;
  const changed = toggleChannel(ch);
  if (!changed) input.checked = isSelected(ch);
}
function isMeasurementChannel(ch: number): boolean {
  return selectedMeasurementChannel.value === ch;
}

/* ── 派生展示 ─────────────────────────────────────────── */

const device = computed(() => scope.state?.device ?? null);
const devInfo = computed(() =>
  describeDeviceState(device.value?.known === true, device.value?.state ?? ''),
);
const hasWaveform = computed(() => scope.waveform !== null);
const selectedLabels = computed(() => scope.selectedChannels.map((ch) => channelLabel(ch)).join('、'));
const measurementPending = computed(() => scope.measurementFeedback.phase === 'pending');

const selectedSpecValue = computed<MeasurementSpecDto | null>(() => selectedSpec());
const selectedMeasurementChannel = computed<number | null>(() => {
  const spec = selectedSpecValue.value;
  if (!spec || isRatioFeature(spec.feature)) return null;
  return Number.isInteger(spec.channel) ? spec.channel : null;
});

const channelValueMap = computed(() => {
  const map = new Map<number, Array<number | null>>();
  const wf = scope.waveform;
  if (wf) {
    for (const item of wf.channels) map.set(item.channel, item.values);
  }
  return map;
});

interface LegendItem {
  channel: number;
  label: string;
  color: string;
  lastValue: number | null;
  hasNullGap: boolean;
  highlighted: boolean;
}

const legend = computed<LegendItem[]>(() => {
  const wf = scope.waveform;
  const selCh = selectedMeasurementChannel.value;
  return scope.selectedChannels.map((channel) => {
    const values = channelValueMap.value.get(channel) ?? [];
    let lastValue: number | null = null;
    let hasNullGap = false;
    for (let i = values.length - 1; i >= 0; i -= 1) {
      const value = values[i];
      if (typeof value === 'number' && Number.isFinite(value)) {
        lastValue = value;
        break;
      }
    }
    if (values.some((value) => value === null)) hasNullGap = true;
    return {
      channel,
      label: channelLabel(channel),
      color: channelColor(channel),
      lastValue: wf ? lastValue : null,
      hasNullGap: wf ? hasNullGap : false,
      highlighted: selCh === channel,
    };
  });
});

const metaItems = computed<Array<{ key: string; label: string; value: string }>>(() => {
  const wf = scope.waveform;
  if (!wf) return [];
  return [
    { key: 'source', label: '来源', value: sourceLabel(wf.source) },
    { key: 'generation', label: '代次', value: String(wf.device_generation) },
    { key: 'frame', label: '帧号', value: `#${wf.sequence_num}` },
    {
      key: 'points',
      label: '点数',
      value: `${wf.time_ms.length} 显示点 / 原帧 ${wf.n_samples} 点`,
    },
    { key: 'rate', label: '采样率', value: `${formatNumber(wf.sample_rate)} Sa/s` },
    {
      key: 'age',
      label: '帧龄',
      value: formatAgeSeconds((waveformAgeMs.value ?? 0) / 1000),
    },
  ];
});

const canvasAria = computed(() => {
  const wf = scope.waveform;
  const winNote = windowSpecs.value.length
    ? `；${windowSpecs.value.length} 个标量测量窗口（${windowSpecs.value.map((w) => w.tag).join('、')}）`
    : '';
  if (!wf) return `实时波形画布：尚无与当前设备代次匹配的波形数据${winNote}`;
  return `实时波形画布：显示 ${selectedLabels.value}，来源 ${sourceLabel(wf.source)}，设备代次 ${wf.device_generation}，帧号 ${wf.sequence_num}，${wf.time_ms.length} 个显示点${winNote}`;
});

interface OverlayInfo {
  title: string;
  detail: string;
  tone: Tone;
  action: 'reconnect' | null;
  actionLabel?: string;
}

const overlay = computed<OverlayInfo | null>(() => {
  if (scope.wsStatus === 'closed') {
    return {
      title: '波形连接已断开',
      detail: scope.wsError || '服务端关闭了波形流；未连接期间不会显示实时波形。',
      tone: 'danger',
      action: 'reconnect',
      actionLabel: '重新连接',
    };
  }
  if (scope.wsStatus === 'reconnecting') {
    return {
      title: '连接断开，正在重连…',
      detail: `第 ${scope.wsRetryCount} 次重连；重连只读取实际状态，不重放旧命令。`,
      tone: 'warn',
      action: 'reconnect',
      actionLabel: '立即重连',
    };
  }
  if (scope.wsStatus === 'connecting' || scope.wsStatus === 'idle') {
    return {
      title: '正在连接波形流…',
      detail: `同源 WebSocket /api/stream（每路 ${STREAM_POINTS_PER_CHANNEL} 点 × `
        + `${Math.max(1, scope.selectedChannels.length)} 路, hz=${STREAM_HZ}）`,
      tone: 'info',
      action: null,
    };
  }

  const st = scope.state;
  if (!scope.bootDone || !st) {
    return {
      title: scope.stateError ? '服务状态未知' : '正在读取服务状态…',
      detail: scope.stateError || '尚未获得 /api/state 投影，不推断设备空闲或故障。',
      tone: scope.stateError ? 'danger' : 'info',
      action: null,
    };
  }
  const d = st.device;
  const info = devInfo.value;
  if (!d.known) {
    return {
      title: '设备状态未知',
      detail: '未获服务端确认；不能根据是否有波形推断健康或故障，也不会默认成空闲。',
      tone: 'unknown',
      action: null,
    };
  }
  const key = info.raw.trim().toLowerCase();
  if (key === 'stopped') {
    return {
      title: 'STOPPED · 等待启动',
      detail: '尚未应用配置（或设备已停止）。应用设备配置后才会开始采集；无波形不代表故障。',
      tone: 'idle',
      action: null,
    };
  }
  if (deviceMayProduceFrames(info)) {
    if (hasWaveform.value) return null;
    return {
      title: '等待触发 / 尚未收到波形帧',
      detail: `设备状态 ${info.code} · ${info.label}；当前没有匹配代次的 waveform 消息。无帧不等于故障。`,
      tone: 'info',
      action: null,
    };
  }
  if (key === 'starting' || key === 'reconfiguring' || key === 'recovering' || key === 'stopping') {
    return {
      title: `设备 ${info.code} · ${info.label}`,
      detail: d.message || '等待设备完成状态转换…',
      tone: info.tone,
      action: null,
    };
  }
  if (key === 'stalled' || key === 'error' || key === 'fatal') {
    return {
      title: `设备 ${info.code} · ${info.label}`,
      detail: d.message || '设备故障：以 device.state / device.message 为准，而不是由无波形推断。',
      tone: 'danger',
      action: null,
    };
  }
  return {
    title: `设备状态 ${info.code}`,
    detail: d.message || '未识别设备状态，不视为健康或空闲。',
    tone: 'unknown',
    action: null,
  };
});

const dimCanvas = computed(() => overlay.value !== null && hasWaveform.value);

/** 慢链路/停帧提示：不是故障判断，只说明当前帧已陈旧且设备仍报采集状态。 */
const staleNote = computed(() => {
  if (overlay.value !== null) return '';
  if (scope.wsStatus !== 'open' || !hasWaveform.value) return '';
  const age = waveformAgeMs.value;
  if (age === null || age <= 2500) return '';
  const info = devInfo.value;
  return `当前波形帧已陈旧（帧龄 ${formatAgeSeconds(age / 1000)}）：设备仍报告 ${info.code} · ${info.label}，但尚未收到新的 waveform；可能等待触发或链路缓慢。`;
});

const conn = computed(() => connectionInfo.value);

function onReconnect(): void {
  reconnectStream();
}


/* 诊断使用已生效定义。仅显式进入测量编辑时展示未提交草稿。 */
interface WindowView {
  tag: string;
  spec: MeasurementSpecDto;
  selected: boolean;
  pending: boolean;
  editable: boolean;
}

const editing = computed(() => desk.tool === 'measurements' || scope.selectionOrigin === 'draft');
const windowSpecs = computed<WindowView[]>(() => {
  const active = new Map(activeSpecs.value.map(m => [m.tag, m]));
  const specs = new Map(active);
  if (editing.value) {
    for (const row of scope.measurementDraft) {
      if (row.spec.tag.trim()) specs.set(row.spec.tag.trim(), canonicalSpec(row.spec));
    }
  }
  return [...specs].filter(([, spec]) => !isRatioFeature(spec.feature)).map(([tag, spec]) => {
    const current = active.get(tag);
    const pending = current !== spec && (!current || specsSignature([spec]) !== specsSignature([current]));
    const selected = scope.selectedMeasurementTag === tag;
    return { spec, tag, pending, selected, editable: selected && canEditSelectedWindow() && scope.windowEditUnlocked };
  });
});

const showChannels = ref(false);
const openList = ref(false);
const lookup = ref('');
const lookupHint = ref('');
type Probe = { ch: number; t: number; start?: number };
const anchor = ref<Probe | null>(null);
const hovered = ref<Probe | null>(null);
const cursor = computed(() => {
  const p = hovered.value ?? anchor.value;
  return p && scope.selectedChannels.includes(p.ch) ? p : null;
});
const sampleIndex = computed(() => {
  const p = cursor.value;
  return p && scope.waveform ? nearestSample(scope.waveform.time_ms, p.t) : -1;
});
const cursorReadout = computed(() => {
  const p = cursor.value;
  if (!p) return null;
  const wf = scope.waveform;
  const values = channelValueMap.value.get(p.ch);
  const channel = channelLabel(p.ch);
  if (p.start !== undefined) {
    const left = Math.min(p.start, p.t), right = Math.max(p.start, p.t);
    const range = wf && values ? sampleRange(wf.time_ms, values, left, right) : null;
    return {
      channel, interval: true,
      time: `${formatNumber(left, 3, 'fixed')}–${formatNumber(right, 3, 'fixed')} ms`,
      voltage: range ? `${formatNumber(range.low, 4, 'fixed')} – ${formatNumber(range.high, 4, 'fixed')} V` : null,
    };
  }
  const i = sampleIndex.value;
  const v = values?.[i];
  const t = wf?.time_ms[i] ?? p.t;
  return {
    channel, interval: false,
    time: `${formatNumber(t, 3, 'fixed')} ms`,
    voltage: v != null ? formatReading(v, 'Mean', 'fixed') : null,
  };
});

function matching(p: Probe) {
  const lo = Math.min(p.t, p.start ?? p.t), hi = Math.max(p.t, p.start ?? p.t);
  return windowSpecs.value.filter(w => {
    const b = windowBounds(w.spec, w.tag, fullFrameDuration());
    return b && b.end > lo && (hi === lo ? b.start <= hi : b.start < hi);
  });
}
const matches = computed(() => cursor.value ? matching(cursor.value) : []);
function chooseWindow(w: WindowView) {
  if (w.pending) selectMeasurementTag(w.tag, 'draft');
  else selectActive(w.tag);
  openList.value = false;
}

function commitProbe(p: Probe) {
  const hits = matching(p).filter(w => w.spec.channel === p.ch);
  if (hits.length === 1) chooseWindow(hits[0]);
  anchor.value = p;
  hovered.value = null;
  desk.hoveredTag = '';
}
function clearProbe() {
  hovered.value = null;
  anchor.value = null;
  lookupHint.value = '';
  desk.hoveredTag = '';
}

function find() {
  const q = lookup.value.trim().toLowerCase();
  if (!q) return;
  lookupHint.value = '';
  const times = q.match(/^(?:ch(\d+)\s+)?(\d+(?:\.\d+)?)\s*(?:ms|毫秒)?(?:\s*(?:-|–|—|~|至|到)\s*(\d+(?:\.\d+)?)\s*(?:ms|毫秒)?)?$/);
  if (times) {
    const ch = times[1] ? Number(times[1]) - 1 : cursor.value?.ch ?? selectedMeasurementChannel.value ?? scope.selectedChannels[0];
    const t = Number(times[3] ?? times[2]);
    const start = times[3] ? Number(times[2]) : undefined;
    if (ch < 0 || ch >= CHANNEL_COUNT || Math.max(t, start ?? 0) > fullFrameDuration()) {
      lookupHint.value = '超出通道或帧时长';
      return;
    }
    const p = { ch, t, start };
    if (!isSelected(ch) && matching(p).filter(w => w.spec.channel === ch).length !== 1) {
      lookupHint.value = '请先显示 ' + channelLabel(ch);
      showChannels.value = true;
      return;
    }
    const view = effectiveView();
    if (Math.min(start ?? t, t) < view.tMin || Math.max(start ?? t, t) > view.tMax) resetWaveformView();
    commitProbe(p);
  } else {
    const worker = workers.value.find(w => w.worker_id.toLowerCase() === q);
    const tag = worker?.measurement_key ?? activeSpecs.value.find(m => m.tag.toLowerCase() === q)?.tag;
    const hits = activeSpecs.value.filter(m => tag ? m.tag === tag : displayName(m.tag).toLowerCase().includes(q));
    if (hits.length !== 1) {
      lookupHint.value = hits.length ? '多个结果，请输入完整标签' : '没有匹配的测量';
      return;
    }
    if (worker) desk.workerId = worker.worker_id;
    selectActive(hits[0].tag, true);
  }
  lookup.value = '';
}

function focusWindows() {
  const selected = windowSpecs.value.filter(w => scope.selectedChannels.includes(w.spec.channel));
  const windows = selected.map(w => windowBounds(w.spec, w.tag, fullFrameDuration())).filter(b => b !== null);
  if (!windows.length) return;
  const a = Math.min(...windows.map(b => b.start)), b = Math.max(...windows.map(b => b.end));
  const pad = (b - a) * .06;
  setWaveformView(Math.max(0, a - pad), Math.min(fullFrameDuration(), b + pad));
}
function locate() {
  const spec = selectedSpecValue.value;
  if (spec) locateMeasurement(spec.tag, scope.selectionOrigin);
}
function channelAt(y: number, layout: Layout): number {
  const channels = scope.selectedChannels;
  return channels[clamp(Math.floor((y - layout.padT) * channels.length / layout.plotH), 0, channels.length - 1)];
}
function timeAt(px: number, layout: Layout): number {
  const { tMin, tMax } = effectiveView();
  return round3(tMin + clamp((px - layout.padL) / layout.plotW, 0, 1) * (tMax - tMin));
}

watch(() => [scope.state?.instance_id, scope.state?.device.generation, scope.state?.device.source], (next, prev) => {
  if (next.some((value, i) => value !== prev[i])) clearProbe();
});
watch(() => [scope.selectedMeasurementTag, scope.selectionOrigin], () => {
  const m = selectedSpecValue.value;
  if (!m || isRatioFeature(m.feature)) { clearProbe(); return; }
  const b = windowBounds(m, m.tag, fullFrameDuration());
  if (!b) return;
  if (anchor.value?.ch === m.channel && matching(anchor.value).some(w => w.tag === m.tag)) return;
  anchor.value = { ch: m.channel, t: (b.start + b.end) / 2 };
});


const lockBadge = computed<{ text: string; tone: Tone }>(() => {
  if (scope.windowEditUnlocked) {
    return { text: `编辑已解锁`, tone: 'warn' };
  }
  return { text: '窗口已锁定', tone: 'idle' };
});

const viewMeta = computed(() => {
  const view = scope.waveformView;
  // 自动视野不显示数值：实际时间域随 waveform 消息可能微调（如 0–498.67 ms），
  // 实时范围请读 canvas 的 data-view-tmin / data-view-tmax；缩放/平移后才显示显式视野。
  if (!view) return '视野：自动（全帧）';
  return `视野：${formatNumber(view.tMin, 2)}–${formatNumber(view.tMax, 2)} ms（已缩放/平移）`;
});

const canvasCursor = computed(() => {
  if (scope.windowEditUnlocked && canEditSelectedWindow()) return 'ew-resize';
  return 'crosshair';
});

function windowRangeText(w: WindowView): string {
  const preview = dragPreview.value;
  const frameDur = fullFrameDuration();
  let start = w.spec.start_ms;
  let end = w.spec.end_ms === 0 ? frameDur : w.spec.end_ms;
  if (preview && preview.tag === w.tag) {
    start = preview.startMs;
    end = preview.endMs;
  }
  if (!Number.isFinite(start) || !Number.isFinite(end)) return '—';
  return `${formatNumber(start, 2)}–${formatNumber(end, 2)} ms`;
}

function onToggleWindowEdit(): void {
  // 进入完整编辑区后再解锁，避免在看不到草稿或回执的页面提交。
  if (!scope.windowEditUnlocked && desk.tool !== 'measurements') openTool('measurements');
  toggleWindowEdit();
}

function onResetView(): void {
  dragPreview.value = null;
  gesture = null;
  resetWaveformView();
}

/* ── Canvas 绘制 ──────────────────────────────────────── */

let resizeObserver: ResizeObserver | null = null;
let rafId = 0;

function scheduleDraw(): void {
  if (rafId !== 0) return;
  rafId = window.requestAnimationFrame(() => {
    rafId = 0;
    draw();
  });
}

const AXIS_FONT = '11px "Cascadia Code", Consolas, "SFMono-Regular", monospace';

interface Layout {
  cssW: number;
  cssH: number;
  padL: number;
  padT: number;
  plotW: number;
  plotH: number;
}

const PAD_L = 88;
const PAD_R = 18;
const PAD_T = 22;
const PAD_B = 25;

function measureLayout(): Layout | null {
  const canvas = canvasRef.value;
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const cssW = Math.max(120, Math.round(rect.width));
  const cssH = Math.max(120, Math.round(rect.height));
  return {
    cssW,
    cssH,
    padL: PAD_L,
    padT: PAD_T,
    plotW: Math.max(20, cssW - PAD_L - PAD_R),
    plotH: Math.max(20, cssH - PAD_T - PAD_B),
  };
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

function round3(value: number): number {
  return Math.round(value * 1000) / 1000;
}

/** 当前可见时间窗口：用户缩放/平移结果，限制在完整帧范围内。 */
function effectiveView(): { tMin: number; tMax: number } {
  const full = waveformDomain.value;
  const visible = waveformVisibleDomain.value;
  const tMin = Math.max(full.tMin, visible.tMin);
  const tMax = Math.min(full.tMax, visible.tMax);
  if (tMax > tMin) return { tMin, tMax };
  return full;
}

/** 完整帧时长（ms），用于 end_ms=0 与拖动边界钳制。 */
function fullFrameDuration(): number {
  const full = waveformDomain.value;
  const duration = currentFrameDurationMs();
  if (duration !== null && duration > 0) return Math.max(duration, full.tMax);
  return Math.max(full.tMax, 1);
}


function windowBounds(
  spec: MeasurementSpecDto,
  tag: string,
  frameDur: number,
): { start: number; end: number } | null {
  let start = spec.start_ms;
  let end = spec.end_ms === 0 ? frameDur : spec.end_ms;
  const preview = dragPreview.value;
  if (preview && preview.tag === tag) {
    start = preview.startMs;
    end = preview.endMs;
  }
  if (!Number.isFinite(start) || !Number.isFinite(end) || !(end > start)) return null;
  return { start, end };
}

function windowPixels(
  spec: MeasurementSpecDto,
  tag: string,
  layout: Layout,
  view: { tMin: number; tMax: number },
  frameDur: number,
): { x1: number; x2: number } | null {
  const bounds = windowBounds(spec, tag, frameDur);
  if (!bounds) return null;
  const span = view.tMax - view.tMin;
  if (!(span > 0)) return null;
  return {
    x1: layout.padL + ((bounds.start - view.tMin) / span) * layout.plotW,
    x2: layout.padL + ((bounds.end - view.tMin) / span) * layout.plotW,
  };
}


function draw(): void {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const layout = measureLayout();
  if (!layout) return;
  const { cssW, cssH, padL, padT, plotW, plotH } = layout;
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
  const { tMin, tMax } = effectiveView();
  if (tMax <= tMin) return;
  const x = (t: number) => padL + ((t - tMin) / (tMax - tMin)) * plotW;
  const line = (x1: number, y1: number, x2: number, y2: number, color: string) => {
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
  };
  const time = scope.waveform?.time_ms ?? [];
  const frameDur = fullFrameDuration();
  const channels = scope.selectedChannels;
  const height = plotH / channels.length;
  const probe = cursor.value;
  const position = sampleIndex.value;
  const maxX = padL + plotW;
  const bottom = padT + plotH;
  const commonColor = '#96a0a9';
  ctx.fillStyle = '#181a1d';
  ctx.fillRect(0, 0, cssW, cssH);
  ctx.font = AXIS_FONT;
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'center';
  // 取 1、2、5 的十进阶梯，缩放后维持易读的时间刻度。
  const approx = (tMax - tMin) / Math.max(2, Math.floor(plotW / 68));
  const decade = 10 ** Math.floor(Math.log10(approx));
  const tick = decade * ([1, 2, 5, 10].find(n => n * decade >= approx) ?? 10);
  for (let t = Math.ceil(tMin / tick) * tick; t <= tMax + tick / 1000; t += tick) {
    const pos = Math.round(x(t)) + .5;
    line(pos, padT, pos, bottom, '#32363b');
    ctx.fillStyle = commonColor;
    ctx.fillText(formatNumber(t, 3), Math.min(pos, cssW - 25), bottom + 12);
  }
  ctx.fillText('ms', padL / 2, bottom + 12);
  const related = selectedSpecValue.value;
  const hot = (w: WindowView) => w.selected || desk.hoveredTag === w.tag || !!(related &&
    isRatioFeature(related.feature) && [related.numerator_tag, related.denominator_tag].includes(w.tag));
  channels.forEach((channel, i) => {
    const top = padT + i * height;
    const floor = top + height;
    const color = channelColor(channel);
    const values = channelValueMap.value.get(channel) ?? [];
    const current = probe?.ch === channel;
    const selected = channel === selectedMeasurementChannel.value;
    const bounds = sampleRange(time, values, -Infinity, Infinity);
    // 每条轨道独立量程，左侧明确标出两端电压，缩放时间时保持量程不变。
    const max = Math.max(.001, bounds?.high ?? 1);
    const min = Math.min(0, bounds?.low ?? 0);
    const step = 10 ** Math.floor(Math.log10(max - min)) / 2;
    const hi = Math.ceil(max / step) * step;
    const lo = Math.floor(min / step) * step;
    const y = (v: number) => floor - 6 - (v - lo) / (hi - lo) * (height - 16);
    ctx.textAlign = 'left';
    if (selected || current) {
      ctx.fillStyle = '#ffffff08';
      ctx.fillRect(0, top, maxX, height);
      ctx.fillStyle = current ? '#ff8b54' : color;
      ctx.fillRect(0, top + 1, 3, height - 2);
    }
    const voltage = values[position];
    ctx.fillStyle = color;
    ctx.font = 'bold 12px Consolas, monospace';
    ctx.fillText(channelLabel(channel), 10, top + height / 2 - 7);
    ctx.fillText(probe && voltage != null ? formatNumber(voltage, 4) + ' V' : '—', 10, top + height / 2 + 9, padL - 14);
    ctx.font = AXIS_FONT;
    ctx.fillStyle = commonColor;
    ctx.textAlign = 'right';
    if (height >= 56) {
      ctx.fillText(formatNumber(hi, 3), padL - 6, top + 9);
      ctx.fillText(formatNumber(lo, 3), padL - 6, floor - 8);
    }
    line(0, Math.round(top) + .5, maxX, Math.round(top) + .5, '#43474d');
    line(padL, top + height / 2, maxX, top + height / 2, '#ffffff0d');
    if (lo < 0) line(padL, y(0), maxX, y(0), '#606368');
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, top, plotW, height);
    ctx.clip();
    const windows = windowSpecs.value.filter(w => w.spec.channel === channel)
      .sort((a, b) => Number(hot(b)) - Number(hot(a)) || a.spec.start_ms - b.spec.start_ms);
    const labels: [number, number][] = [];
    for (const w of windows) {
      const px = windowPixels(w.spec, w.tag, layout, { tMin, tMax }, frameDur);
      if (!px || px.x1 > maxX || px.x2 < padL) continue;
      const focus = hot(w);
      const ink = w.pending ? '#ffca6c' : focus ? '#ff8a4c' : color;
      ctx.fillStyle = ink + (focus ? '2b' : '12');
      ctx.fillRect(px.x1, top, Math.max(1, px.x2 - px.x1), height);
      ctx.setLineDash(w.pending ? [3, 3] : []);
      for (const edge of [px.x1, px.x2]) {
        line(edge, top, edge, floor, ink + (focus ? 'd9' : '50'));
        if (w.editable) {
          ctx.fillStyle = ink;
          ctx.fillRect(edge - 2, top + height / 2 - 7, 4, 14);
        }
      }
      ctx.setLineDash([]);
      const label = w.tag + (w.pending ? '*' : '');
      const width = Math.min(ctx.measureText(label).width + 7, plotW / 3);
      const left = clamp((px.x1 + px.x2 - width) / 2, padL, maxX - width);
      if (labels.some(([a, b]) => a < left + width + 3 && b + 3 > left)) continue;
      labels.push([left, left + width]);
      ctx.fillStyle = focus ? ink : '#22272a';
      ctx.fillRect(left, top + 1, width, 14);
      ctx.textAlign = 'center';
      ctx.fillStyle = focus ? '#181a1d' : ink;
      ctx.fillText(label, left + width / 2, top + 8, width - 4);
    }
    ctx.lineWidth = 1.4;
    ctx.strokeStyle = color;
    ctx.beginPath();
    let penDown = false;
    for (let j = 0; j < time.length; j++) {
      const value = values[j];
      if (value == null || !Number.isFinite(value)) { penDown = false; continue; }
      const xx = x(time[j]), yy = y(value);
      if (penDown) ctx.lineTo(xx, yy);
      else {
        ctx.moveTo(xx, yy);
        if (values[j + 1] == null) {
          ctx.fillStyle = color;
          ctx.fillRect(xx - 1, yy - 1, 2, 2);
        }
      }
      penDown = true;
    }
    ctx.stroke();
    ctx.restore();
    if (probe && voltage != null && position >= 0 && time[position] >= tMin && time[position] <= tMax) {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x(time[position]), y(voltage), current ? 3.7 : 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
  });
  line(padL, padT, padL, bottom, '#54585e');
  line(0, bottom, maxX, bottom, '#45494d');
  if (probe) {
    const t = probe.start === undefined && position >= 0 ? time[position] : probe.t;
    const start = probe.start ?? t;
    if (Math.max(t, start) < tMin || Math.min(t, start) > tMax) return;
    if (probe.start !== undefined) {
      const startX = clamp(x(start), padL, maxX);
      ctx.fillStyle = '#ffd09518';
      ctx.fillRect(startX, padT, clamp(x(t), padL, maxX) - startX, plotH);
      line(startX, padT, startX, bottom, '#ffc394');
    }
    const point = clamp(x(t), padL, maxX);
    ctx.setLineDash([4, 3]);
    line(point, padT, point, bottom, '#e3e3da');
    ctx.setLineDash([]);
    ctx.fillStyle = '#ecece8';
    ctx.textAlign = 'center';
    ctx.fillText(formatNumber(t, 3) + ' ms', clamp(point, padL, cssW - 48), padT / 2);
  }
}

/* ── 交互：选择 / 拖动窗口 / 平移 / 缩放 ───────────────── */

const dragPreview = ref<DragPreview | null>(null);

type WindowDragMode = 'start' | 'end' | 'move';

interface DragPreview {
  tag: string;
  startMs: number;
  endMs: number;
  mode: WindowDragMode;
}

interface WindowDrag {
  kind: 'window';
  mode: WindowDragMode;
  tag: string;
  originX: number;
  origStart: number;
  origEnd: number;
  frameDur: number;
  tMin: number;
  tMax: number;
  moved: boolean;
}

interface PanGesture {
  kind: 'pan';
  originX: number;
  originY: number;
  origTMin: number;
  origTMax: number;
  fullMin: number;
  fullMax: number;
  moved: boolean;

}

interface ProbeGesture {
  kind: 'probe';
  originX: number;
  probe: Probe;
}

let gesture: WindowDrag | PanGesture | ProbeGesture | null = null;

function eventPoint(event: PointerEvent): { px: number; py: number } | null {
  const canvas = canvasRef.value;
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  return { px: event.clientX - rect.left, py: event.clientY - rect.top };
}

function hitWindow(
  w: WindowView,
  px: number,
  py: number,
  layout: Layout,
  view: { tMin: number; tMax: number },
  frameDur: number,
  handlePx: number,
): WindowDragMode | null {
  if (py < layout.padT - 4 || py > layout.padT + layout.plotH + 4) return null;
  if (channelAt(py, layout) !== w.spec.channel) return null;
  const pxRange = windowPixels(w.spec, w.tag, layout, view, frameDur);
  if (!pxRange) return null;
  const left = Math.min(pxRange.x1, pxRange.x2);
  const right = Math.max(pxRange.x1, pxRange.x2);
  if (Math.abs(px - pxRange.x1) <= handlePx) return 'start';
  if (Math.abs(px - pxRange.x2) <= handlePx) return 'end';
  if (px >= left && px <= right) return 'move';
  return null;
}


function onPointerDown(event: PointerEvent): void {
  if (event.button !== 0 && event.button !== 1) return;
  const layout = measureLayout();
  const point = eventPoint(event);
  if (!layout || !point) return;
  const { px, py } = point;
  if (
    px < layout.padL - 8 ||
    px > layout.padL + layout.plotW + 8 ||
    py < layout.padT - 4 ||
    py > layout.padT + layout.plotH + 4
  ) {
    return;
  }
  const view = effectiveView();
  const frameDur = fullFrameDuration();

  // 1) 仅“选中行 + 草稿标量行 + 已解锁”可拖动窗口（边界把手 7px，或窗口内部整体移动）。
  const pan = event.shiftKey || event.button === 1;
  if (!pan && scope.windowEditUnlocked && canEditSelectedWindow()) {
    const selectedWindow = windowSpecs.value.find((w) => w.selected && w.editable);
    if (selectedWindow) {
      const mode = hitWindow(selectedWindow, px, py, layout, view, frameDur, 7);
      if (mode) {
        const start = selectedWindow.spec.start_ms;
        const end = selectedWindow.spec.end_ms === 0 ? frameDur : selectedWindow.spec.end_ms;
        gesture = {
          kind: 'window',
          mode,
          tag: selectedWindow.tag,
          originX: px,
          origStart: start,
          origEnd: end,
          frameDur,
          tMin: view.tMin,
          tMax: view.tMax,
          moved: false,
        };
        dragPreview.value = { tag: selectedWindow.tag, startMs: start, endMs: end, mode };
        try {
          canvasRef.value?.setPointerCapture(event.pointerId);
        } catch {
          /* pointer capture 不可用不影响事件处理 */
        }
        event.preventDefault();
        return;
      }
    }
  }


  // 普通拖动只读取区间，Shift 或中键拖动平移。

  const full = waveformDomain.value;
  gesture = pan ? {
    kind: 'pan',
    originX: px,
    originY: py,
    origTMin: view.tMin,
    origTMax: view.tMax,
    fullMin: full.tMin,
    fullMax: full.tMax,
    moved: false,
  } : {
    kind: 'probe', originX: px, probe: { ch: channelAt(py, layout), t: timeAt(px, layout) },
  };
  try {
    canvasRef.value?.setPointerCapture(event.pointerId);
  } catch {
    /* ignore */
  }
  event.preventDefault();
}


function onPointerLeave(): void {
  if (gesture) return;
  hovered.value = null;
  desk.hoveredTag = '';
}

function onPointerMove(event: PointerEvent): void {
  const layout = measureLayout();
  const point = eventPoint(event);
  if (!layout || !point) return;
  const { px, py } = point;
  if (!gesture) {
    if (px < layout.padL || px > layout.padL + layout.plotW || py < layout.padT || py > layout.padT + layout.plotH) {
      onPointerLeave();
      return;
    }
    const p = { ch: channelAt(py, layout), t: timeAt(px, layout) };
    hovered.value = p;
    const hits = matching(p).filter(w => w.spec.channel === p.ch);
    desk.hoveredTag = hits.length === 1 ? hits[0].tag : '';
    return;
  }
  const dx = px - gesture.originX;
  if (gesture.kind === 'probe') {
    const { ch, t } = gesture.probe;
    hovered.value = Math.abs(dx) < 3 ? { ch, t } : { ch, t: timeAt(px, layout), start: t };
    return;
  }

  if (gesture.kind === 'window') {
    if (!gesture.moved && Math.abs(dx) < 2) return;
    gesture.moved = true;
    const scale = (gesture.tMax - gesture.tMin) / layout.plotW;
    const delta = dx * scale;
    const minWidth = Math.max(0.05, gesture.frameDur * 0.0005);
    let start = gesture.origStart;
    let end = gesture.origEnd;
    if (gesture.mode === 'start') {
      start = clamp(gesture.origStart + delta, 0, Math.max(0, gesture.origEnd - minWidth));
    } else if (gesture.mode === 'end') {
      end = clamp(gesture.origEnd + delta, gesture.origStart + minWidth, gesture.frameDur);
    } else {
      const width = gesture.origEnd - gesture.origStart;
      const nextStart = clamp(gesture.origStart + delta, 0, Math.max(0, gesture.frameDur - width));
      start = nextStart;
      end = nextStart + width;
    }
    dragPreview.value = {
      tag: gesture.tag,
      startMs: round3(start),
      endMs: round3(end),
      mode: gesture.mode,
    };
    event.preventDefault();
    return;
  }

  if (!gesture.moved && Math.abs(dx) < 3) return;
  const fullSpan = gesture.fullMax - gesture.fullMin;
  const span = gesture.origTMax - gesture.origTMin;
  if (!(span > 0) || span >= fullSpan - 1e-9) {
    // 当前已是全帧：无平移空间，拖动不产生视野变化。
    gesture.moved = true;
    return;
  }
  gesture.moved = true;
  const delta = -(dx / layout.plotW) * span;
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
  if (tMax > tMin) setWaveformView(tMin, tMax);
  event.preventDefault();
}

function finishGesture(commit: boolean): void {
  const active = gesture;
  gesture = null;
  if (!active) {
    dragPreview.value = null;
    return;
  }
  if (active.kind === 'window') {
    const preview = dragPreview.value;
    dragPreview.value = null;
    if (commit && active.moved && preview) {
      // 松开时只提交一次完整有效快照；pending 防重入由 store 保证。
      void commitWindowDrag(preview.tag, preview.startMs, preview.endMs);
    }
    return;
  }

  if (active.kind === 'probe') {
    if (commit) commitProbe(hovered.value?.start !== undefined ? hovered.value : active.probe);
    else onPointerLeave();
  }
}

function onPointerUp(event: PointerEvent): void {
  if (!gesture) return;
  event.preventDefault();
  finishGesture(true);
}

function onPointerCancel(): void {
  finishGesture(false);
}

function onWheel(event: WheelEvent): void {
  const layout = measureLayout();
  const point = eventPoint(event as unknown as PointerEvent);
  if (!layout || !point) return;
  const full = waveformDomain.value;
  const fullSpan = full.tMax - full.tMin;
  if (!(fullSpan > 0)) return;
  event.preventDefault();
  const view = effectiveView();
  const ratio = clamp((point.px - layout.padL) / layout.plotW, 0, 1);
  const factor = event.deltaY > 0 ? 1.2 : 1 / 1.2;
  const minSpan = Math.max(fullSpan / 500, 0.1);
  const span = clamp((view.tMax - view.tMin) * factor, minSpan, fullSpan);
  if (span >= fullSpan * 0.999) {
    resetWaveformView();
    return;
  }
  const cursor = view.tMin + ratio * (view.tMax - view.tMin);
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
  setWaveformView(tMin, tMax);
}

watch(
  () => [
    scope.waveform,
    scope.selectedChannels,
    scope.waveformView,
    scope.selectedMeasurementTag,
    scope.windowEditUnlocked,
    windowSpecs.value,
    cursor.value,
    desk.hoveredTag,
    dragPreview.value,
    scope.state?.device?.known,
    scope.state?.device?.generation,
    scope.state?.device?.source,
    scope.measurementFeedback.phase,
  ],
  () => scheduleDraw(),
  { flush: 'post' },
);

function cancelOnEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape') return;
  onPointerCancel();
  openList.value = showChannels.value = false;
}

onMounted(() => {
  window.addEventListener('keydown', cancelOnEscape);
  const canvas = canvasRef.value;
  if (canvas && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => scheduleDraw());
    resizeObserver.observe(canvas);
  }
  scheduleDraw();
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', cancelOnEscape);
  gesture = null;
  dragPreview.value = null;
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
  <section class="surface main-wave" data-testid="waveform-panel" aria-labelledby="waveform-title">
    <header class="instrument-bar grain" data-testid="waveform-window-tools">
      <h2 id="waveform-title">主示波器</h2>
      <span class="tag-selection" data-testid="measurement-selection-indicator" :data-selected-tag="scope.selectedMeasurementTag || ''">
        <button v-if="scope.selectedMeasurementTag" type="button" class="selected-key mono" data-testid="measurement-selection-clear"
          title="清除选中并恢复临时显示的通道" @click="selectMeasurementTag(null)">{{ scope.selectedMeasurementTag }} ×</button>
      </span>
      <button class="inline-key" data-testid="locate-window" :disabled="selectedMeasurementChannel === null" @click="locate">定位</button>
      <span class="grow"></span>
      <span v-show="desk.tool === 'measurements'" class="wave-lock" :class="'tone-' + lockBadge.tone" data-testid="waveform-window-lock"
        :data-locked="scope.windowEditUnlocked ? 'false' : 'true'">{{ lockBadge.text }}</span>
      <button v-show="desk.tool === 'measurements'" class="key" data-testid="waveform-window-edit-toggle" :aria-pressed="scope.windowEditUnlocked"
        :disabled="!canEditSelectedWindow() || measurementPending" @click="onToggleWindowEdit"
        title="选择与草稿一致的标量测量，解锁后拖动会提交完整测量快照">{{ scope.windowEditUnlocked ? '锁定' : '编辑窗口' }}</button>
      <button class="key" data-testid="focus-windows" :disabled="!windowSpecs.length" @click="focusWindows">适配测量</button>
      <button class="key" data-testid="waveform-reset-view" @click="onResetView">全帧</button>
      <button class="key" data-testid="window-menu" :aria-expanded="openList" @click="openList = !openList; showChannels = false">窗口 {{ windowSpecs.length }} ▾</button>
      <button class="key" data-testid="channel-menu" :aria-expanded="showChannels" @click="showChannels = !showChannels; openList = false">通道 {{ scope.selectedChannels.length }}/4 ▾</button>
    </header>
    <div v-show="showChannels" class="instrument-pop channels-pop" @keydown.esc="showChannels = false">
      <div class="pop-top"><b>可见通道 · 最多 {{ MAX_VISIBLE_CHANNELS }} 路</b>
        <span class="grow"></span><button class="inline-key" @click="showChannels = false">完成</button>
      </div>
      <fieldset class="channel-picker" data-testid="channel-picker">
        <legend class="sr-only">选择通道</legend>
        <div class="channel-chips">
          <label
            v-for="ch in CHANNEL_COUNT"
            :key="ch"
            class="channel-chip"
            :class="{
              'is-selected': isSelected(ch - 1),
              'is-disabled': isChannelDisabled(ch - 1),
              'is-measurement-channel': isMeasurementChannel(ch - 1),
            }"
            :style="{ '--ch-color': CHANNEL_COLORS[ch - 1] }"
            :title="channelTitle(ch - 1)"
            :data-testid="`channel-chip-${ch - 1}`"
            :data-measurement-channel="isMeasurementChannel(ch - 1) ? 'true' : 'false'"
          >
            <input
              type="checkbox"
              class="channel-checkbox"
              :data-testid="`channel-toggle-${ch - 1}`"
              :checked="isSelected(ch - 1)"
              :disabled="isChannelDisabled(ch - 1)"
              :aria-label="`显示 ${channelLabel(ch - 1)}（ai${ch - 1}）`"
              @change="onToggle(ch - 1, $event)"
            />
            <span class="channel-swatch" aria-hidden="true"></span>
            <span class="channel-name">{{ channelLabel(ch - 1) }} <span class="channel-ai">ai{{ ch - 1 }}</span></span>
          </label>
        </div>
        <p class="field-hint channel-hint">
          {{ selectedLabels }} · 切换时仅重连显示流。选中隐藏通道的测量项会临时显示该通道。
        </p>
      </fieldset>
    </div>
    <div v-show="openList" class="instrument-pop windows-pop" @keydown.esc="openList = false">
      <div class="pop-top"><b>测量窗 · 选择后可定位</b><span class="grow"></span>
        <button class="inline-key" @click="openList = false">完成</button>
      </div>
      <div v-if="windowSpecs.length" class="window-picker" data-testid="waveform-window-picker" aria-label="测量窗口标签（点击仅选中）">
        <span class="tiny window-picker-label">标量测量</span>
        <button
          v-for="w in windowSpecs"
          :key="w.tag"
          type="button"
          class="window-chip"
          :class="{ 'is-selected': w.selected, 'is-pending': w.pending }"
          :style="{ '--ch-color': channelColor(w.spec.channel) }"
          :data-testid="`measurement-window-chip-${w.tag}`"
          :data-tag="w.tag"
          :data-selected="w.selected ? 'true' : 'false'"
          :data-pending="w.pending ? 'true' : 'false'"
          :data-color="channelColor(w.spec.channel)"
          :title="`点击仅选中 ${w.tag}（不改变视野）`"
          @click="chooseWindow(w)"
        >
          <span class="window-chip-swatch" aria-hidden="true"></span>
          <span class="mono">{{ w.tag }}</span>
          <span class="tiny">{{ w.spec.feature }} · {{ windowRangeText(w) }}{{ w.pending ? ' · 待提交' : '' }}</span>
        </button>
      </div>
      <p v-else class="field-hint">当前没有标量测量窗</p>
    </div>
    <p v-if="scope.windowEditUnlocked" class="edit-hint" data-testid="waveform-window-edit-hint">
      拖动 {{ scope.selectedMeasurementTag }} 的边界或整个窗口，松开将提交完整测量草稿。按 Esc 取消拖动。
      <strong v-if="scope.measurementFeedback.phase !== 'idle'" role="status">{{ scope.measurementFeedback.message }}</strong>
    </p>
    <div class="wave-stage" :class="{ 'is-dimmed': dimCanvas }">
      <canvas
        ref="canvasRef"
        class="wave-canvas"
        :style="{ cursor: canvasCursor }"
        data-testid="waveform-canvas"
        :data-view-tmin="effectiveView().tMin"
        :data-view-tmax="effectiveView().tMax"
        :data-frame-duration="fullFrameDuration()"
        :data-pad-left="PAD_L"
        :data-pad-right="PAD_R"
        :data-pad-top="PAD_T"
        :data-pad-bottom="PAD_B"
        role="img"
        :aria-label="canvasAria"
        @pointerleave="onPointerLeave"
        @lostpointercapture="onPointerCancel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerCancel"
        @wheel="onWheel"
      ></canvas>

      <div
        v-if="overlay"
        class="wave-overlay"
        :class="`overlay-${overlay.tone}`"
        data-testid="waveform-overlay"
        :data-overlay-tone="overlay.tone"
        role="status"
        aria-live="polite"
      >
        <span class="wave-overlay-mark" aria-hidden="true"></span>
        <div class="wave-overlay-text">
          <strong>{{ overlay.title }}</strong>
          <p>{{ overlay.detail }}</p>
        </div>
        <button
          v-if="overlay.action === 'reconnect'"
          type="button"
          class="btn btn-secondary btn-sm"
          data-testid="waveform-reconnect"
          @click="onReconnect"
        >
          {{ overlay.actionLabel || '重新连接' }}
        </button>
      </div>

      <div
        v-if="dragPreview"
        class="wave-window-preview"
        data-testid="waveform-window-preview"
        :data-tag="dragPreview.tag"
        :data-start-ms="dragPreview.startMs"
        :data-end-ms="dragPreview.endMs"
        :data-mode="dragPreview.mode"
        role="status"
        aria-live="polite"
      >
        窗口拖动预览（待提交）：<strong class="mono">{{ dragPreview.tag }}</strong>
        {{ formatNumber(dragPreview.startMs, 2) }}–{{ formatNumber(dragPreview.endMs, 2) }} ms
        <span class="tiny">· 松开后提交一次完整有效快照</span>
      </div>

      <div v-if="staleNote" class="wave-stale" data-testid="waveform-stale-note" role="status">
        {{ staleNote }}
      </div>
    </div>
    <div class="probe-bar">
      <form class="probe-query" @submit.prevent="find">
        <input v-model="lookup" data-testid="wave-lookup" autocomplete="off" placeholder="时间 / 标签 / Worker"
          title="输入 35、CH5 31-39 ms、m18、w0 或测量名称" aria-label="按时间、标签、名称或 Worker 查找" @input="lookupHint = ''" @keydown.esc="lookup = ''; clearProbe()" />
        <button type="submit" class="inline-key" aria-label="查找">↵</button>
      </form>
      <span v-if="lookupHint" class="warning" role="status">{{ lookupHint }}</span>
      <button v-else-if="cursorReadout" type="button" class="probe-value mono" :class="{ 'is-range': cursorReadout.interval }"
        data-testid="probe-reading" @click="clearProbe" title="显示抽稀后最近点或范围内的电压上下界。单击清除">
        <span>{{ cursorReadout.channel }}</span>
        <span class="probe-time" :style="{ '--reading-ch': cursorReadout.time.length }">{{ cursorReadout.time }}</span>
        <span v-if="cursorReadout.voltage" class="probe-voltage" :style="{ '--reading-ch': cursorReadout.voltage.length + 2 }">
          <span>≈</span>{{ cursorReadout.voltage }}
        </span>
        <span v-else>{{ cursorReadout.interval ? '无有效显示点' : '—' }}</span>
        <span aria-label="清除读数">×</span>
      </button>
      <span v-else class="probe-prompt">点击固定时刻，拖动查区间</span>
      <div v-if="matches.length" class="match-list" data-testid="probe-matches">
        <button v-for="w in matches" :key="w.tag" type="button" class="small-key mono" :aria-pressed="w.selected"
          :title="displayName(w.tag) + ' · ' + windowRangeText(w)" @click="chooseWindow(w)"
          @mouseenter="desk.hoveredTag = w.tag" @mouseleave="desk.hoveredTag = ''">
          {{ channelLabel(w.spec.channel) }} {{ w.tag }}
        </button>
      </div>
      <details class="frame-details">
        <summary class="mono" data-testid="frame-details">{{ scope.waveform ? '#' + scope.waveform.sequence_num : '帧信息' }} ▴</summary>
        <div class="instrument-pop">
          <div class="pop-top"><b>通道末个有效点</b><span class="grow"></span>
            <span class="mono" data-testid="waveform-view-meta">{{ viewMeta }}</span>
          </div>
          <div class="wave-under">
            <div class="wave-legend" data-testid="waveform-legend" aria-label="通道颜色图例">
              <div
                v-for="item in legend"
                :key="item.channel"
                class="legend-item"
                :class="{ 'is-measurement-selected': item.highlighted }"
                :data-testid="`waveform-legend-${item.channel}`"
                :data-measurement-selected="item.highlighted ? 'true' : 'false'"
              >
                <span class="legend-swatch" :style="{ background: item.color }" aria-hidden="true"></span>
                <span class="legend-name">{{ item.label }}</span>
                <span class="legend-ai mono">ai{{ item.channel }}</span>
                <span class="legend-value mono">
                  {{ scope.waveform ? (item.lastValue !== null ? formatReading(item.lastValue, 'Mean') : '—') : '—' }}
                </span>
                <span v-if="item.hasNullGap" class="legend-gap" title="该通道本帧存在 null 缺失值，折线在缺失处断开">含缺失</span>
              </div>
            </div>

            <div class="wave-meta" data-testid="waveform-meta" aria-label="波形帧元数据">
              <template v-if="metaItems.length">
                <span v-for="item in metaItems" :key="item.key" class="meta-pill" :data-meta="item.key">
                  <span class="meta-key">{{ item.label }}</span>
                  <span class="meta-val mono">{{ item.value }}</span>
                </span>
                <span class="meta-pill" data-meta="received">
                  <span class="meta-key">消息时间</span>
                  <span class="meta-val mono">{{ formatClock(scope.wsLastMessageAt) }}</span>
                </span>
              </template>
              <span v-else class="meta-empty">
                {{ overlay ? overlay.title : '尚无波形数据' }} · 连接：{{ conn.label }}
              </span>
            </div>
          </div>
          <p>≈ 为抽稀显示点的近似读数。单点取最近时刻，区间取显示点中的最小和最大电压。</p>
        </div>
      </details>
    </div>
  </section>
</template>
