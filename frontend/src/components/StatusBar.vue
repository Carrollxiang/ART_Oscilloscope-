<script setup lang="ts">
/**
 * 顶部状态栏：服务实例、mock/真实模式、连接状态、设备状态与代次/revision。
 * 所有信息来自权威 state 投影；未知一律显示“未知”，不默认为健康/空闲。
 */
import { computed } from 'vue';
import { connectionInfo, scope } from '../store';
import {
  describeDeviceState,
  modeInfo,
  sourceLabel,
  formatAgeSeconds,
  formatClock,
  type Tone,
} from '../format';

const device = computed(() => scope.state?.device ?? null);
const measurement = computed(() => scope.state?.measurement ?? null);

const devInfo = computed(() =>
  describeDeviceState(device.value?.known === true, device.value?.state ?? ''),
);
const mode = computed(() => modeInfo(scope.state?.mock ?? null));
const conn = computed(() => connectionInfo.value);

const instanceFull = computed(() => {
  if (!scope.bootDone) return '读取中…';
  return scope.state?.instance_id || '未知';
});

const serviceState = computed<{ text: string; tone: Tone }>(() => {
  if (!scope.bootDone) return { text: '读取服务状态中…', tone: 'info' };
  if (!scope.state) return { text: '服务状态未知', tone: 'unknown' };
  if (scope.state.running === true) return { text: '服务运行中', tone: 'ok' };
  if (scope.state.running === false) return { text: '服务已停止', tone: 'danger' };
  return { text: '运行状态未知', tone: 'unknown' };
});

const modeRaw = computed(() => {
  if (scope.state?.mock === true) return 'mock';
  if (scope.state?.mock === false) return 'real';
  return 'unknown';
});

const feedbackText = computed(() => {
  const fb = scope.state?.feedback;
  if (!fb || fb.known !== true) return '反馈状态未知（第一阶段未启用）';
  return `反馈任务 ${fb.running_count ?? 0}/${fb.total_count ?? 0} 运行（只读，未启用操作）`;
});

const latestFrameText = computed(() => {
  const fitted = scope.state?.latest_fitted;
  if (!fitted) return '尚无匹配当前代次/revision 的读数';
  return `#${fitted.sequence_num} · 帧龄 ${formatAgeSeconds(fitted.age_s)}${fitted.source ? ` · ${sourceLabel(fitted.source)}` : ''}`;
});

const deviceMeta = computed(() => {
  if (!device.value) return [] as string[];
  const d = device.value;
  const parts: string[] = [];
  if (d.known) {
    parts.push(`代次 ${d.generation}`);
    parts.push(`来源 ${d.source ? sourceLabel(d.source) : '未知'}`);
    parts.push(`配置版本 v${d.config_revision}`);
  }
  return parts;
});

const wsTitle = computed(() => conn.value.detail);
</script>

<template>
  <header class="statusbar" data-testid="statusbar">
    <div class="statusbar-top">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 40 28" width="34" height="24" role="presentation" focusable="false">
            <path
              d="M2 15 H8 L11 7 L15 22 L19 4 L23 18 L26 12 L29 15 H38"
              fill="none"
              stroke="currentColor"
              stroke-width="2.4"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </span>
        <div class="brand-text">
          <h1 class="brand-title">
            ART 数字示波器 <span class="brand-tag">第一阶段控制台</span>
          </h1>
          <div class="brand-sub">设备显式应用 · 模拟/替身采集 · Mean 测量 · 配置草稿 · 无真实输出</div>
        </div>
      </div>

      <div class="status-chips" aria-label="服务与连接概览">
        <span class="chip chip-mono" data-testid="service-instance" :title="`服务实例 id：${instanceFull}`">
          <span class="chip-key">实例</span>
          <span class="chip-val instance-id">{{ instanceFull }}</span>
        </span>
        <span class="chip" data-testid="service-mode" :data-mode="modeRaw" :title="`模式：${mode.code} · ${mode.label}`">
          <span class="dot" :class="`tone-bg-${mode.tone}`" aria-hidden="true"></span>
          {{ mode.code }} · {{ mode.label }}
        </span>
        <span class="chip" data-testid="service-running" :title="serviceState.text">
          <span class="dot" :class="`tone-bg-${serviceState.tone}`" aria-hidden="true"></span>
          {{ serviceState.text }}
        </span>
        <span
          class="chip"
          data-testid="connection-status"
          :data-connection="scope.wsStatus"
          :title="wsTitle"
          role="status"
          aria-live="polite"
        >
          <span class="dot" :class="`tone-bg-${conn.tone}`" :data-live="scope.wsStatus === 'open' ? 'true' : 'false'" aria-hidden="true"></span>
          波形流 {{ conn.label }}
        </span>
      </div>
    </div>

    <div
      class="status-strip"
      data-testid="device-status"
      role="status"
      aria-live="polite"
      :data-device-known="device?.known ? 'true' : 'false'"
    >
      <div class="status-primary">
        <span class="status-caption">设备</span>
        <span
          class="state-badge"
          :class="`tone-${devInfo.tone}`"
          data-testid="device-state"
          :data-state="devInfo.raw"
          :data-known="device?.known ? 'true' : 'false'"
          :title="device?.known ? `原始状态：${devInfo.raw || '（空）'}` : '未获服务端确认'"
        >
          <span class="state-code">{{ devInfo.code }}</span>
          <span class="state-label">{{ devInfo.label }}</span>
        </span>
        <span class="status-message" data-testid="device-message">
          {{ device?.message || (device?.known ? '（无状态说明）' : '尚未从服务端确认设备状态') }}
        </span>
        <span v-if="device?.requires_attention" class="badge badge-danger" data-testid="device-attention">需人工关注</span>
        <span v-if="device?.recovery_attempt" class="badge badge-warn">恢复尝试 {{ device.recovery_attempt }}</span>
      </div>

      <dl class="status-facts">
        <div class="fact">
          <dt>设备代次</dt>
          <dd data-testid="device-generation">{{ device?.known ? device.generation : '—' }}</dd>
        </div>
        <div class="fact">
          <dt>来源</dt>
          <dd data-testid="device-source">{{ device?.known && device.source ? sourceLabel(device.source) : '未知' }}</dd>
        </div>
        <div class="fact">
          <dt>配置版本</dt>
          <dd data-testid="config-revision">{{ device?.known ? `v${device.config_revision}` : '—' }}</dd>
        </div>
        <div class="fact">
          <dt>测量版本</dt>
          <dd data-testid="measurement-revision">
            {{ measurement?.known ? `v${measurement.revision}` : '未知' }}
          </dd>
        </div>
        <div class="fact fact-wide">
          <dt>最新读数</dt>
          <dd data-testid="latest-frame-summary">{{ latestFrameText }}</dd>
        </div>
        <div class="fact fact-wide">
          <dt>反馈</dt>
          <dd data-testid="feedback-summary">{{ feedbackText }}</dd>
        </div>
      </dl>

      <div v-if="device?.known" class="status-foot">
        <span v-if="deviceMeta.length">{{ deviceMeta.join(' · ') }}</span>
        <span v-if="device.incident_id">故障事件 {{ device.incident_id }}</span>
        <span v-if="scope.wsLastMessageAt">WS 最近消息 {{ formatClock(scope.wsLastMessageAt) }}</span>
        <span v-if="scope.stateLoadedAt">状态读取于 {{ formatClock(scope.stateLoadedAt) }}</span>
      </div>
    </div>
  </header>
</template>
