<script setup lang="ts">
/**
 * 设备面板：
 *  - “已生效设备摘要”只读展示 state.device（服务端权威）；
 *  - “设备草稿”是本地可编辑表单，状态推送不会回填覆盖；只有“重新读取配置”才会替换草稿；
 *  - 测试只用草稿，重试只用生效配置。应用草稿时只对 ok:true 且 outcome=applied 显示已应用。
 */
import { computed, ref } from 'vue';
import NumberInput from './NumberInput.vue';
import {
  applyAiChannelsText,
  DEFAULT_CHANNEL_MAX,
  DEFAULT_CHANNEL_MIN,
  DEFAULT_VERTICAL_RANGE,
  parseAiChannels,
  round6,
  TERMINAL_CONFIGS,
  TRIGGER_SLOPES,
  ACQUISITION_MODES,
} from '../drafts';
import {
  applyDevice,
  deviceDraftMatchesApplied,
  deviceValidation,
  retryDevice,
  scope,
  testDevice,
} from '../store';
import {
  acquisitionModeLabel,
  channelColor,
  channelLabel,
  describeDeviceState,
  formatClock,
  formatNumber,
  formatSeconds,
  slopeLabel,
  sourceLabel,
  terminalLabel,
  type Tone,
} from '../format';

const validation = computed(() => deviceValidation.value);
const pending = computed(() => scope.deviceFeedback.phase === 'pending');
const feedback = computed(() => scope.deviceFeedback);
const testFeedback = computed(() => scope.deviceTestFeedback);
const retryFeedback = computed(() => scope.deviceRetryFeedback);
const testPending = computed(() => testFeedback.value.phase === 'pending');
const retryPending = computed(() => retryFeedback.value.phase === 'pending');
const anyPending = computed(() => pending.value || testPending.value || retryPending.value);
const device = computed(() => scope.state?.device ?? null);
const devInfo = computed(() =>
  describeDeviceState(device.value?.known === true, device.value?.state ?? ''),
);

const channels = computed(() => parseAiChannels(scope.deviceDraft.params.ai_channels));
const channelsText = computed(() => {
  const list = channels.value;
  if (list.length === 0) return '无效 AI 通道（channels_enabled 暂为空）';
  return `[${list.join(', ')}] · ${list.length} 路（${channelLabel(list[0])}–${channelLabel(list[list.length - 1])}）`;
});

const triggerNote = ref('');

function onAiChannelsInput(event: Event): void {
  const value = (event.target as HTMLInputElement).value;
  const result = applyAiChannelsText(scope.deviceDraft, value);
  triggerNote.value = result.triggerAdjusted
    ? `AI 通道变化后，ART 触发源已自动调整为首个启用通道 ai${result.channels[0]}（连续模式要求触发源位于启用通道内）。`
    : '';
}

function onTriggerSourceInput(): void {
  triggerNote.value = '';
}

function onDurationInput(value: number | null): void {
  const draft = scope.deviceDraft;
  draft.duration = value;
  const rate = draft.config.sample_rate;
  if (value === null || rate === null || !Number.isFinite(rate) || rate <= 0) {
    draft.config.record_length = null;
    return;
  }
  let record = Math.round(value * rate);
  const maxRecord = Math.floor(rate * 60);
  if (record < 2) {
    record = 2;
    draft.duration = round6(2 / rate);
  }
  if (record > maxRecord) {
    record = maxRecord;
    draft.duration = round6(maxRecord / rate);
  }
  draft.config.record_length = record;
}

function onRecordLengthInput(value: number | null): void {
  const draft = scope.deviceDraft;
  if (value === null) {
    draft.config.record_length = null;
    return;
  }
  const record = Math.round(value);
  draft.config.record_length = record;
  const rate = draft.config.sample_rate;
  if (rate !== null && Number.isFinite(rate) && rate > 0) {
    draft.duration = round6(record / rate);
  }
}

function onSampleRateInput(value: number | null): void {
  const draft = scope.deviceDraft;
  draft.config.sample_rate = value;
  if (value === null || !Number.isFinite(value) || value <= 0) return;
  if (draft.duration !== null && Number.isFinite(draft.duration)) {
    let record = Math.round(draft.duration * value);
    const maxRecord = Math.floor(value * 60);
    if (record < 2) {
      record = 2;
      draft.duration = round6(record / value);
    }
    if (record > maxRecord) {
      record = maxRecord;
      draft.duration = 60;
    }
    draft.config.record_length = record;
  }
}

function isKnownTerminal(value: string): boolean {
  return (TERMINAL_CONFIGS as readonly string[]).includes(value);
}
function isKnownSlope(value: string): boolean {
  return (TRIGGER_SLOPES as readonly string[]).includes(value);
}
function isKnownMode(value: string): boolean {
  return (ACQUISITION_MODES as readonly string[]).includes(value);
}

type RangeKind = 'vertical_ranges' | 'channel_min_vals' | 'channel_max_vals';
function rangeNumber(kind: RangeKind, ch: number): number | null {
  const value = scope.deviceDraft.config[kind][ch];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}
function setRange(kind: RangeKind, ch: number, value: number | null): void {
  const draft = scope.deviceDraft;
  const list = draft.config[kind];
  const fallback = kind === 'vertical_ranges' ? DEFAULT_VERTICAL_RANGE : kind === 'channel_min_vals' ? DEFAULT_CHANNEL_MIN : DEFAULT_CHANNEL_MAX;
  while (list.length <= ch) list.push(fallback);
  list[ch] = value === null || !Number.isFinite(value) ? Number.NaN : value;
}

const lastAction = ref('apply');

async function onApply(): Promise<void> {
  if (anyPending.value || !validation.value.ok || !scope.draftsReady) return;
  lastAction.value = 'apply';
  await applyDevice();
}

async function onTest(): Promise<void> {
  if (anyPending.value || !validation.value.ok || !scope.draftsReady) return;
  lastAction.value = 'device-test';
  await testDevice();
}

async function onRetry(): Promise<void> {
  if (anyPending.value) return;
  lastAction.value = 'device-retry';
  await retryDevice();
}

const phaseLabel = computed(() => {
  switch (feedback.value.phase) {
    case 'pending':
      return '等待结果';
    case 'applied':
      return '已应用成功';
    case 'failed':
      return '未生效';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

const testPhaseLabel = computed(() => {
  switch (testFeedback.value.phase) {
    case 'pending':
      return '等待测试结果';
    case 'passed':
      return '通讯测试通过';
    case 'failed':
      return '未通过 / 未执行';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

const retryPhaseLabel = computed(() => {
  switch (retryFeedback.value.phase) {
    case 'pending':
      return '等待重试结果';
    case 'accepted':
      return '重试请求已完成';
    case 'failed':
      return '重试未成功';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

const draftBadge = computed<{ text: string; tone: Tone }>(() => {
  if (!scope.draftsReady) return { text: '草稿 · 读取中', tone: 'idle' };
  if (pending.value) return { text: '草稿 · 应用请求进行中', tone: 'info' };
  if (testPending.value) return { text: '草稿 · 通讯测试进行中（未应用）', tone: 'info' };
  if (retryPending.value) return { text: '草稿 · 重试连接进行中', tone: 'info' };
  if (!validation.value.ok) return { text: '草稿 · 有校验错误', tone: 'danger' };
  if (scope.lastAppliedDeviceSignature === null) return { text: '草稿 · 尚未在本页应用', tone: 'idle' };
  if (deviceDraftMatchesApplied.value) return { text: '草稿与上次成功应用一致', tone: 'ok' };
  return { text: '草稿有未应用更改', tone: 'warn' };
});

const activeDurationText = computed(() => {
  const active = device.value?.active;
  if (!active || !active.sample_rate || active.sample_rate <= 0) return '—';
  return formatSeconds(active.record_length / active.sample_rate, 4);
});

function onTerminalChange(event: Event): void {
  scope.deviceDraft.params.terminal_config = (event.target as HTMLSelectElement).value;
}
function onArtSlopeChange(event: Event): void {
  scope.deviceDraft.params.trigger_slope = (event.target as HTMLSelectElement).value;
}
function onModeChange(event: Event): void {
  scope.deviceDraft.config.acquisition_mode = (event.target as HTMLSelectElement).value;
}
function onHwSlopeChange(event: Event): void {
  scope.deviceDraft.config.trigger_slope = (event.target as HTMLSelectElement).value;
}

const receipts = computed(() => [
  { id: 'apply', label: '应用', phase: phaseLabel.value, value: feedback.value },
  { id: 'device-test', label: '通讯测试', phase: testPhaseLabel.value, value: testFeedback.value },
  { id: 'device-retry', label: '重试', phase: retryPhaseLabel.value, value: retryFeedback.value },
]);
</script>

<template>
  <div class="tool-stack" data-testid="device-panel" aria-label="采集设置">
    <!-- 独立主操作条：重要按钮单独置顶放大 -->
    <section class="surface action-bar" aria-label="采集设备操作">
      <div class="action-bar-meta">
        <h2>采集设备配置</h2>
        <div class="action-bar-sub">
          <span :class="'state-' + draftBadge.tone" data-testid="device-draft-state">{{ draftBadge.text }}</span>
          <template v-if="device?.known && device.active">
            <span aria-hidden="true"> · </span>
            <span class="mono">{{ device.active.device_name || '—' }} · {{ formatNumber(device.active.sample_rate) }} Sa/s · {{ device.active.record_length }} 点</span>
          </template>
        </div>
      </div>
      <span class="grow"></span>
      <div class="action-bar-buttons">
        <button
          type="button"
          class="key action-secondary"
          data-testid="device-retry"
          :disabled="anyPending"
          title="使用最近已生效配置重试连接，不读取页面草稿"
          @click="onRetry"
        >
          <span v-if="retryPending" class="spinner" aria-hidden="true"></span>
          {{ retryPending ? '正在重试…' : '重试连接' }}
        </button>
        <button
          type="button"
          class="key action-secondary"
          data-testid="device-test"
          :disabled="anyPending || !scope.draftsReady || !validation.ok"
          :title="!validation.ok ? '请先修正设备草稿校验错误' : '按当前草稿测试硬件通讯（不应用）'"
          @click="onTest"
        >
          <span v-if="testPending" class="spinner" aria-hidden="true"></span>
          {{ testPending ? '正在测试通讯…' : '测试硬件通讯' }}
        </button>
        <button
          type="button"
          class="key action-primary"
          data-testid="apply-device"
          :disabled="anyPending || !scope.draftsReady || !validation.ok"
          :title="!validation.ok ? '请先修正设备草稿校验错误' : '显式应用当前设备草稿'"
          @click="onApply"
        >
          <span v-if="pending" class="spinner" aria-hidden="true"></span>
          {{ pending ? '正在应用…' : '应用设备配置' }}
        </button>
      </div>
    </section>

    <section class="device-tools tools-grid">
      <article class="surface tool-pane">
        <header class="instrument-bar grain">
          <h2>采样与触发参数</h2>
        </header>
      <div class="scroll-pane device-fields">
        <div
          v-if="device?.known && device.requires_attention"
          class="fault-region"
          data-testid="device-fault"
          :data-incident-id="device.incident_id"
          :data-recovery-attempt="device.recovery_attempt"
          role="alert"
          aria-live="assertive"
        >
          <div class="fault-head">
            <span class="fault-mark" aria-hidden="true">!</span>
            <div class="fault-title">
              <strong>硬件故障 · 需要人工关注</strong>
              <span class="fault-incident mono" data-testid="device-fault-incident">
                事件 #{{ device.incident_id || '（服务端未提供 incident_id）' }}
              </span>
            </div>
            <span class="badge badge-danger" data-testid="device-fault-state">设备状态 {{ devInfo.code }}</span>
          </div>
          <p class="fault-message" data-testid="device-fault-message">
            {{ device.message || '服务端标记 requires_attention，但未提供故障说明；请以设备状态与日志为准。' }}
          </p>
          <p class="fault-hint" data-testid="device-fault-log-hint">
            故障事件已记录到服务端硬件 journal / 日志，请查看日志与硬件接线后再人工重试。核心最多自动重连一次；恢复后仍需重新手动放行真实输出。
            <template v-if="device.recovery_attempt"> 本次已尝试恢复 {{ device.recovery_attempt }} 次。</template>

          </p>
          <div class="fault-actions">
            <button
              type="button"
              class="key"
              data-testid="device-fault-retry"
              :disabled="anyPending"
              title="POST /api/device/retry {}：使用最近已生效配置重试连接，不读取页面草稿"
              @click="onRetry"
            >
              <span v-if="retryPending" class="spinner" aria-hidden="true"></span>
              {{ retryPending ? '正在重试…' : '人工重试连接（使用最近生效配置）' }}
            </button>
            <span class="action-hint">
              重试不读取当前草稿；是否恢复以权威设备状态为准。
            </span>
          </div>
        </div>
        <fieldset data-testid="device-draft-form" :disabled="anyPending || !scope.draftsReady">
          <legend class="sr-only">设备与采集参数</legend>
          <div v-if="scope.deviceLoadNotes.length" class="note-box" data-testid="device-load-notes">
            <strong>草稿回填提示：</strong>
            <ul>
              <li v-for="note in scope.deviceLoadNotes" :key="note">{{ note }}</li>
            </ul>
          </div>
          <div class="section-line"><h3>硬件连接</h3><span class="quiet">AI 通道按连续编号填写，例如 ai0:15</span></div>
          <div class="sampling-grid">
            <div class="field">
              <label for="device-name">设备名 <span class="req" aria-hidden="true">*</span></label>
              <input
                id="device-name"
                v-model="scope.deviceDraft.params.device_name"
                class="input"
                type="text"
                data-testid="device-name"
                autocomplete="off"
                placeholder="Dev42"
                aria-required="true"
              />
            </div>
            <div class="field">
              <label for="ai-channels">AI 通道 <span class="req" aria-hidden="true">*</span></label>
              <input
                id="ai-channels"
                :value="scope.deviceDraft.params.ai_channels"
                class="input mono"
                type="text"
                data-testid="ai-channels"
                autocomplete="off"
                placeholder="ai0:15"
                aria-required="true"
                @input="onAiChannelsInput"
              />
            </div>
            <div class="field">
              <label for="terminal-config">接地方式</label>
              <select
                id="terminal-config"
                class="input"
                data-testid="terminal-config"
                :value="scope.deviceDraft.params.terminal_config"
                @change="onTerminalChange"
              >
                <option v-if="!isKnownTerminal(scope.deviceDraft.params.terminal_config)" :value="scope.deviceDraft.params.terminal_config">
                  未识别：{{ scope.deviceDraft.params.terminal_config || '（空）' }}
                </option>
                <option v-for="item in TERMINAL_CONFIGS" :key="item" :value="item">{{ terminalLabel(item) }}</option>
              </select>
            </div>
            <div class="field">
              <label for="read-timeout">读取超时 <span class="unit">s</span></label>
              <NumberInput
                id="read-timeout"
                v-model="scope.deviceDraft.params.read_timeout"
                data-testid="read-timeout"
                :min="0"
                :max="60"
                :step="0.5"
                placeholder="5"
              />
            </div>
          </div>
          <div class="section-line"><h3>采样</h3><span class="quiet">采样率、时长和记录长度联动</span></div>
          <div class="sampling-grid">
            <div class="field">
              <label for="sample-rate">采样率 <span class="unit">Sa/s</span></label>
              <NumberInput
                id="sample-rate"
                :model-value="scope.deviceDraft.config.sample_rate"
                data-testid="sample-rate"
                :min="1"
                :max="250000"
                :step="1000"
                placeholder="30000"
                @update:model-value="onSampleRateInput"
              />
            </div>
            <div class="field">
              <label for="duration">时长 <span class="unit">s</span></label>
              <NumberInput
                id="duration"
                :model-value="scope.deviceDraft.duration"
                data-testid="duration"
                :min="0.001"
                :max="60"
                :step="0.01"
                placeholder="0.5"
                @update:model-value="onDurationInput"
              />
            </div>
            <div class="field">
              <label for="record-length">记录长度 <span class="unit">点/帧</span></label>
              <NumberInput
                id="record-length"
                :model-value="scope.deviceDraft.config.record_length"
                data-testid="record-length"
                :min="2"
                :step="1"
                inputmode="numeric"
                placeholder="15000"
                @update:model-value="onRecordLengthInput"
              />
            </div>
            <div class="field">
              <label for="acquisition-mode">采集模式</label>
              <select
                id="acquisition-mode"
                class="input"
                data-testid="acquisition-mode"
                :value="scope.deviceDraft.config.acquisition_mode"
                @change="onModeChange"
              >
                <option v-if="!isKnownMode(scope.deviceDraft.config.acquisition_mode)" :value="scope.deviceDraft.config.acquisition_mode">
                  未识别：{{ scope.deviceDraft.config.acquisition_mode || '（空）' }}
                </option>
                <option v-for="item in ACQUISITION_MODES" :key="item" :value="item">
                  {{ item === 'continuous' ? '连续 · 软件分帧' : '有限 · 硬件触发' }}
                </option>
              </select>
            </div>
          </div>
          <div class="section-line"><h3>触发</h3><span class="quiet">连续模式下，ART 触发源可留空或选用已启用的通道</span></div>
          <div class="sampling-grid trigger-grid">
            <span class="quiet">ART</span>
            <div class="field">
              <label for="art-trigger-source">ART 触发源</label>
              <input
                id="art-trigger-source"
                v-model="scope.deviceDraft.params.trigger_source"
                class="input mono"
                type="text"
                list="art-trigger-options"
                data-testid="art-trigger-source"
                autocomplete="off"
                placeholder="ai12（留空关闭触发）"
                @input="onTriggerSourceInput"
              />
              <datalist id="art-trigger-options">
                <option v-for="ch in channels" :key="ch" :value="`ai${ch}`">{{ channelLabel(ch) }}</option>
              </datalist>
            </div>
            <div class="field">
              <label for="art-trigger-slope">触发边沿</label>
              <select
                id="art-trigger-slope"
                class="input"
                data-testid="art-trigger-slope"
                :value="scope.deviceDraft.params.trigger_slope"
                @change="onArtSlopeChange"
              >
                <option v-if="!isKnownSlope(scope.deviceDraft.params.trigger_slope)" :value="scope.deviceDraft.params.trigger_slope">
                  未识别：{{ scope.deviceDraft.params.trigger_slope || '（空）' }}
                </option>
                <option v-for="item in TRIGGER_SLOPES" :key="item" :value="item">{{ slopeLabel(item) }}</option>
              </select>
            </div>
            <div class="field">
              <label for="art-trigger-level">触发电平 <span class="unit">V</span></label>
              <NumberInput
                id="art-trigger-level"
                v-model="scope.deviceDraft.params.trigger_level"
                data-testid="art-trigger-level"
                :step="0.1"
                placeholder="1.0"
              />
            </div>
            <span class="quiet">硬件</span>
            <div class="field">
              <label for="hw-trigger-source">硬件触发通道</label>
              <NumberInput
                id="hw-trigger-source"
                v-model="scope.deviceDraft.config.trigger_source"
                data-testid="hw-trigger-source"
                :min="0"
                :max="15"
                :step="1"
                inputmode="numeric"
                placeholder="0"
              />
            </div>
            <div class="field">
              <label for="hw-trigger-slope">触发边沿</label>
              <select
                id="hw-trigger-slope"
                class="input"
                data-testid="hw-trigger-slope"
                :value="scope.deviceDraft.config.trigger_slope"
                @change="onHwSlopeChange"
              >
                <option v-if="!isKnownSlope(scope.deviceDraft.config.trigger_slope)" :value="scope.deviceDraft.config.trigger_slope">
                  未识别：{{ scope.deviceDraft.config.trigger_slope || '（空）' }}
                </option>
                <option v-for="item in TRIGGER_SLOPES" :key="item" :value="item">{{ slopeLabel(item) }}</option>
              </select>
            </div>
            <div class="field">
              <label for="hw-trigger-level">触发电平 <span class="unit">V</span></label>
              <NumberInput
                id="hw-trigger-level"
                v-model="scope.deviceDraft.config.trigger_level"
                data-testid="hw-trigger-level"
                :step="0.1"
                placeholder="0.0"
              />
            </div>
          </div>
          <p v-if="triggerNote" class="note-inline" data-testid="trigger-auto-note" role="status">{{ triggerNote }}</p>
        </fieldset>
        <div v-if="!validation.ok" class="error-box" data-testid="device-validation" role="alert">
          <strong>设备草稿校验未通过（不会发送请求）：</strong>
          <ul>
            <li v-for="error in validation.errors" :key="error">{{ error }}</li>
          </ul>
        </div>
        <section class="applied-device" data-testid="active-device-summary" aria-label="已生效设备摘要">
          <div class="section-line">
            <h3>已生效配置</h3>
            <strong v-if="device?.known" :class="'state-' + devInfo.tone" data-testid="active-device-state">{{ devInfo.code }} · {{ devInfo.label }}</strong>
            <span class="grow"></span>
            <span v-if="device?.known" class="quiet">{{ sourceLabel(device.source) }} · v{{ device.config_revision }} · 读取于 {{ formatClock(scope.stateLoadedAt) }}</span>
          </div>
          <p v-if="!device?.known" class="quiet" data-testid="active-device-unknown">设备状态尚未确认。</p>
          <div v-else-if="device.active" class="active-params" data-testid="active-device-config">
            <span><b>设备</b>{{ device.active.device_name || '—' }} · {{ device.active.ai_channels }}</span>
            <span><b>采样</b>{{ formatNumber(device.active.sample_rate) }} Sa/s · {{ device.active.record_length }} 点 · {{ activeDurationText }}</span>
            <span><b>模式</b>{{ acquisitionModeLabel(device.active.acquisition_mode) }}</span>
            <span><b>接地</b>{{ device.active.terminal_config ? terminalLabel(device.active.terminal_config) : '—' }}</span>
            <span><b>ART 触发</b>{{ device.active.trigger_source || '—' }}
              <template v-if="device.active.trigger_source"> · {{ slopeLabel(device.active.trigger_slope) }} · {{ formatNumber(device.active.trigger_level) }} V</template>
            </span>
            <span><b>超时</b>{{ device.active.read_timeout ? device.active.read_timeout + ' s' : '—' }}</span>
          </div>
          <p v-else class="quiet" data-testid="active-device-none">尚无已生效配置。上方参数为本地草稿。</p>
        </section>
      </div>
    </article>
    <aside class="surface tool-pane" data-testid="channel-ranges">
      <header class="instrument-bar grain">
        <h2>通道量程</h2>
        <span class="quiet">{{ channels.length }} 路 · 草稿</span>
        <span class="grow"></span>
        <span class="quiet">单位 V</span>
      </header>
      <fieldset class="scroll-pane range-fields" :disabled="anyPending || !scope.draftsReady">
        <legend class="sr-only">各通道量程与上下限</legend>
        <p v-if="!channels.length" class="empty-note">输入有效的 AI 通道后编辑量程。</p>
          <div v-else class="range-scroll">
            <table class="instrument-table">
              <caption class="sr-only">当前启用通道的垂直量程与电压上下限</caption>
              <thead>
                <tr>
                  <th scope="col">通道</th>
                  <th scope="col">量程 / V</th>
                  <th scope="col">下限 / V</th>
                  <th scope="col">上限 / V</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="ch in channels" :key="ch" :data-testid="`channel-range-row-${ch}`">
                  <th scope="row">
                    <span class="ch-dot" :style="{ background: channelColor(ch) }" aria-hidden="true"></span>
                    {{ channelLabel(ch) }} <span class="tiny mono">ai{{ ch }}</span>
                  </th>
                  <td>
                    <NumberInput
                      :model-value="rangeNumber('vertical_ranges', ch)"
                      :data-testid="`channel-range-${ch}`"
                      :aria-label="`${channelLabel(ch)} 垂直量程（V）`"
                      :min="0"
                      :step="0.5"
                      @update:model-value="(value) => setRange('vertical_ranges', ch, value)"
                    />
                  </td>
                  <td>
                    <NumberInput
                      :model-value="rangeNumber('channel_min_vals', ch)"
                      :data-testid="`channel-min-${ch}`"
                      :aria-label="`${channelLabel(ch)} 电压下限（V）`"
                      :step="0.5"
                      @update:model-value="(value) => setRange('channel_min_vals', ch, value)"
                    />
                  </td>
                  <td>
                    <NumberInput
                      :model-value="rangeNumber('channel_max_vals', ch)"
                      :data-testid="`channel-max-${ch}`"
                      :aria-label="`${channelLabel(ch)} 电压上限（V）`"
                      :step="0.5"
                      @update:model-value="(value) => setRange('channel_max_vals', ch, value)"
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
      </fieldset>
      <footer class="pane-foot range-summary" data-testid="channels-enabled-summary">{{ channelsText }}</footer>
    </aside>
    <div v-show="receipts.some(r => r.value.phase !== 'idle')" class="surface device-receipts">
      <div class="receipt-tabs" v-if="receipts.filter(r => r.value.phase !== 'idle').length > 1">
        <template v-for="r of receipts" :key="r.id">
          <button v-if="r.value.phase !== 'idle'" class="small-key" :aria-pressed="lastAction === r.id" @click="lastAction = r.id">{{ r.label }}</button>
        </template>
      </div>
      <div v-for="{ id, label, value, phase } of receipts" v-show="lastAction === id" :key="id"
        :class="['result-box', 'result-' + value.phase]" :data-testid="id + '-result'" :data-phase="value.phase"
        :data-outcome="value.outcome || ''" role="status">
        <div class="result-head">
          <span class="result-badge">{{ label }} · {{ phase }}</span>
          <span v-if="value.phase === 'pending'" :data-testid="id + '-pending-request'" class="result-meta mono">请求 #{{ value.localRequestId }}</span>
          <span v-else class="result-meta mono">
            <template v-if="value.requestId || value.localRequestId">请求 #{{ value.requestId || value.localRequestId }}</template>
            <template v-if="value.changeId !== null"> · change #{{ value.changeId }}</template>
            <template v-if="value.outcome"> · outcome {{ value.outcome }}</template>
            <template v-if="value.errorCode"> · {{ value.errorCode }}</template>
            <template v-if="value.httpStatus !== null"> · HTTP {{ value.httpStatus }}</template>
          </span>
        </div>
        <span class="result-message" :data-testid="id + '-message'">{{ value.message }}</span>
        <span v-if="value.phase === 'unknown'" class="result-note"> 已重读设备状态，未自动重试。请核对实际生效配置。</span>
        <span v-else-if="value.phase === 'passed'" class="result-note"> 仅通讯测试通过，未应用草稿。</span>
        <span v-else-if="value.phase === 'accepted'" class="result-note"> 请核对设备状态，真实输出仍需人工放行。</span>
      </div>
    </div>
  </section>
  </div>
</template>
