<script setup lang="ts">
/**
 * 实时波形面板：原生 Canvas 2D 自绘（无图表库）。
 *  - 通道选择最多 4 路、至少 1 路，变化后重连 /api/stream?channels=...&points=1000&hz=10；
 *  - 只绘制与当前设备代次/来源匹配的 waveform 消息；value=null 处断开折线，绝不替换为 0；
 *  - 空态明确区分：连接断开 / 正在连接 / 等待启动 / 等待触发（无帧）/ 设备故障 / 状态未知。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  MAX_VISIBLE_CHANNELS,
  STREAM_HZ,
  STREAM_POINTS,
  connectionInfo,
  reconnectStream,
  scope,
  toggleChannel,
  waveformAgeMs,
} from '../store';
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

/* ── 派生展示 ─────────────────────────────────────────── */

const device = computed(() => scope.state?.device ?? null);
const devInfo = computed(() =>
  describeDeviceState(device.value?.known === true, device.value?.state ?? ''),
);
const hasWaveform = computed(() => scope.waveform !== null);
const selectedLabels = computed(() => scope.selectedChannels.map((ch) => channelLabel(ch)).join('、'));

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
}

const legend = computed<LegendItem[]>(() => {
  const wf = scope.waveform;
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
  if (!wf) return '实时波形画布：尚无与当前设备代次匹配的波形数据';
  return `实时波形画布：显示 ${selectedLabels.value}，来源 ${sourceLabel(wf.source)}，设备代次 ${wf.device_generation}，帧号 ${wf.sequence_num}，${wf.time_ms.length} 个显示点`;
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
      detail: `同源 WebSocket /api/stream（points=${STREAM_POINTS}, hz=${STREAM_HZ}）`,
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

function drawGrid(
  ctx: CanvasRenderingContext2D,
  padL: number,
  padT: number,
  plotW: number,
  plotH: number,
  tMin: number,
  tMax: number,
  yMin: number,
  yMax: number,
): void {
  ctx.lineWidth = 1;
  ctx.font = AXIS_FONT;
  const xTicks = 5;
  for (let i = 0; i <= xTicks; i += 1) {
    const ratio = i / xTicks;
    const x = Math.round(padL + ratio * plotW) + 0.5;
    ctx.strokeStyle = i === 0 || i === xTicks ? 'rgba(148, 180, 214, 0.22)' : 'rgba(148, 180, 214, 0.09)';
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
    const value = tMin + ratio * (tMax - tMin);
    ctx.fillStyle = '#8195aa';
    ctx.textAlign = i === 0 ? 'left' : i === xTicks ? 'right' : 'center';
    ctx.textBaseline = 'top';
    ctx.fillText(`${formatNumber(value, 2)} ms`, x, padT + plotH + 8);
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
    ctx.fillStyle = '#8195aa';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText(`${formatNumber(value, 2)} V`, padL - 8, y);
  }
  // 0 V 参考线
  if (yMin < 0 && yMax > 0) {
    const y0 = padT + (1 - (0 - yMin) / (yMax - yMin)) * plotH;
    ctx.strokeStyle = 'rgba(232, 238, 246, 0.22)';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, Math.round(y0) + 0.5);
    ctx.lineTo(padL + plotW, Math.round(y0) + 0.5);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.strokeStyle = 'rgba(148, 180, 214, 0.30)';
  ctx.strokeRect(padL + 0.5, padT + 0.5, plotW - 1, plotH - 1);
  ctx.fillStyle = '#8195aa';
  ctx.textAlign = 'right';
  ctx.textBaseline = 'bottom';
  ctx.fillText('时间 / ms', padL + plotW, padT - 4);
}

function draw(): void {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const cssW = Math.max(120, Math.round(rect.width));
  const cssH = Math.max(120, Math.round(rect.height));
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

  // 画布底色
  const bg = ctx.createLinearGradient(0, 0, 0, cssH);
  bg.addColorStop(0, '#08111d');
  bg.addColorStop(1, '#050a12');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, cssW, cssH);

  const padL = 62;
  const padR = 18;
  const padT = 22;
  const padB = 36;
  const plotW = Math.max(20, cssW - padL - padR);
  const plotH = Math.max(20, cssH - padT - padB);

  const wf = scope.waveform;
  if (!wf || wf.time_ms.length === 0 || wf.channels.length === 0) {
    drawGrid(ctx, padL, padT, plotW, plotH, 0, 1, -1, 1);
    return;
  }

  // 只绘制当前选中通道，按通道号升序；后端未返回的通道记为无数据。
  const selected = scope.selectedChannels.slice().sort((a, b) => a - b);
  const byChannel = new Map<number, Array<number | null>>();
  for (const item of wf.channels) byChannel.set(item.channel, item.values);
  const series = selected.map((channel) => ({
    channel,
    values: byChannel.get(channel) ?? [],
  }));

  // 时间域（仅有限 time_ms）
  let tMin = Infinity;
  let tMax = -Infinity;
  for (const t of wf.time_ms) {
    if (typeof t === 'number' && Number.isFinite(t)) {
      if (t < tMin) tMin = t;
      if (t > tMax) tMax = t;
    }
  }
  if (!Number.isFinite(tMin) || !Number.isFinite(tMax)) {
    tMin = 0;
    tMax = 1;
  } else if (tMin === tMax) {
    tMax = tMin + 1;
  }

  // 电压域：所选通道有限值的最小/最大；全缺失时不使用 0 充当数据。
  let yMin = Infinity;
  let yMax = -Infinity;
  let finiteCount = 0;
  for (const item of series) {
    const n = Math.min(item.values.length, wf.time_ms.length);
    for (let i = 0; i < n; i += 1) {
      const v = item.values[i];
      const t = wf.time_ms[i];
      if (typeof v !== 'number' || !Number.isFinite(v)) continue;
      if (typeof t !== 'number' || !Number.isFinite(t)) continue;
      finiteCount += 1;
      if (v < yMin) yMin = v;
      if (v > yMax) yMax = v;
    }
  }
  const hasFinite = finiteCount > 0;
  if (!hasFinite) {
    yMin = -1;
    yMax = 1;
  } else if (yMin === yMax) {
    const delta = Math.max(Math.abs(yMin) * 0.1, 0.5);
    yMin -= delta;
    yMax += delta;
  } else {
    const padding = (yMax - yMin) * 0.08;
    yMin -= padding;
    yMax += padding;
  }

  drawGrid(ctx, padL, padT, plotW, plotH, tMin, tMax, yMin, yMax);

  ctx.save();
  ctx.beginPath();
  ctx.rect(padL, padT, plotW, plotH);
  ctx.clip();

  for (const item of series) {
    const color = channelColor(item.channel);
    const n = Math.min(item.values.length, wf.time_ms.length);
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.7;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.beginPath();
    let drawing = false;
    let seriesFinite = 0;
    let lastX = 0;
    let lastY = 0;
    for (let i = 0; i < n; i += 1) {
      const t = wf.time_ms[i];
      const v = item.values[i];
      // null / 非有限值：断开折线，绝不补 0。
      if (typeof v !== 'number' || !Number.isFinite(v) || typeof t !== 'number' || !Number.isFinite(t)) {
        drawing = false;
        continue;
      }
      const x = padL + ((t - tMin) / (tMax - tMin)) * plotW;
      const y = padT + (1 - (v - yMin) / (yMax - yMin)) * plotH;
      if (!drawing) {
        ctx.moveTo(x, y);
        drawing = true;
      } else {
        ctx.lineTo(x, y);
      }
      seriesFinite += 1;
      lastX = x;
      lastY = y;
    }
    ctx.stroke();
    // 单点（或只有孤立有限点）时用圆点保证可见。
    if (seriesFinite === 1) {
      ctx.beginPath();
      ctx.arc(lastX, lastY, 2.6, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.restore();

  if (!hasFinite) {
    ctx.fillStyle = 'rgba(232, 238, 246, 0.72)';
    ctx.font = '13px "Segoe UI", "Microsoft YaHei", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('本帧所选通道均为缺失值（null）；不以 0 代替，也不绘制折线。', padL + plotW / 2, padT + plotH / 2);
  }
}

watch(
  () => [scope.waveform, scope.selectedChannels],
  () => scheduleDraw(),
  { flush: 'post' },
);

onMounted(() => {
  const canvas = canvasRef.value;
  if (canvas && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => scheduleDraw());
    resizeObserver.observe(canvas);
  }
  scheduleDraw();
});

onBeforeUnmount(() => {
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
  <section class="panel" data-testid="waveform-panel" aria-labelledby="waveform-title">
    <header class="panel-head">
      <div class="panel-heading">
        <span class="section-index" aria-hidden="true">02</span>
        <div>
          <h2 id="waveform-title" class="panel-title">实时波形 <span class="title-sub">原生 Canvas · 显示抽取不入测量</span></h2>
          <p class="panel-desc">
            仅显示与当前设备代次/来源匹配的 waveform 消息（time_ms / channels[].values）。null 值断线，不替换为 0；切换通道会用新的 channels 参数重连波形流。
          </p>
        </div>
      </div>
      <div class="panel-badges">
        <span
          class="badge"
          :class="`tone-${conn.tone}`"
          data-testid="waveform-connection"
          :data-connection="scope.wsStatus"
        >
          <span class="dot" :class="`tone-bg-${conn.tone}`" aria-hidden="true"></span>
          波形流 {{ conn.code }}
        </span>
        <span class="badge badge-muted">最多 {{ MAX_VISIBLE_CHANNELS }} 路 · {{ STREAM_POINTS }} 点 · {{ STREAM_HZ }} Hz</span>
      </div>
    </header>

    <fieldset class="channel-picker" data-testid="channel-picker">
      <legend>可见通道（0-based 通道号显示为 CH1…CH16；最多 {{ MAX_VISIBLE_CHANNELS }} 路，至少 1 路）</legend>
      <div class="channel-chips">
        <label
          v-for="ch in CHANNEL_COUNT"
          :key="ch"
          class="channel-chip"
          :class="{ 'is-selected': isSelected(ch - 1), 'is-disabled': isChannelDisabled(ch - 1) }"
          :style="{ '--ch-color': CHANNEL_COLORS[ch - 1] }"
          :title="channelTitle(ch - 1)"
          :data-testid="`channel-chip-${ch - 1}`"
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
        当前选择：<span class="mono">{{ selectedLabels }}</span>。选择变化立即重连
        <code>/api/stream?channels={{ scope.selectedChannels.join(',') }}&amp;points={{ STREAM_POINTS }}&amp;hz={{ STREAM_HZ }}</code>
        ；重连只恢复实际状态，不重放旧命令。
      </p>
    </fieldset>

    <div class="wave-stage" :class="{ 'is-dimmed': dimCanvas }">
      <canvas
        ref="canvasRef"
        class="wave-canvas"
        data-testid="waveform-canvas"
        role="img"
        :aria-label="canvasAria"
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

      <div v-if="staleNote" class="wave-stale" data-testid="waveform-stale-note" role="status">
        {{ staleNote }}
      </div>
    </div>

    <div class="wave-under">
      <div class="wave-legend" data-testid="waveform-legend" aria-label="通道颜色图例">
        <div
          v-for="item in legend"
          :key="item.channel"
          class="legend-item"
          :data-testid="`waveform-legend-${item.channel}`"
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
  </section>
</template>
