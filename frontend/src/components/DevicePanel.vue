<script setup lang="ts">
/**
 * 设备面板：
 *  - “已生效设备摘要”只读展示 state.device（服务端权威）；
 *  - “设备草稿”是本地可编辑表单，状态推送不会回填覆盖；只有“重新读取配置”才会替换草稿；
 *  - “应用设备配置”是唯一发写请求的入口，只对 ok:true 且 outcome=applied 显示已应用。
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
  scope,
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

async function onApply(): Promise<void> {
  if (pending.value || !validation.value.ok || !scope.draftsReady) return;
  await applyDevice();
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

const draftBadge = computed<{ text: string; tone: Tone }>(() => {
  if (!scope.draftsReady) return { text: '草稿 · 读取中', tone: 'idle' };
  if (pending.value) return { text: '草稿 · 应用请求进行中', tone: 'info' };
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
</script>

<template>
  <section class="panel" data-testid="device-panel" aria-labelledby="device-panel-title">
    <header class="panel-head">
      <div class="panel-heading">
        <span class="section-index" aria-hidden="true">01</span>
        <div>
          <h2 id="device-panel-title" class="panel-title">设备配置 <span class="title-sub">草稿 → 显式应用</span></h2>
          <p class="panel-desc">
            编辑只会修改本地草稿；点击“应用设备配置”才会经 ConfigControl / ConfigWorker 生效。服务端状态推送不会回填覆盖草稿，只有“重新读取配置”才会替换草稿。
          </p>
        </div>
      </div>
      <div class="panel-badges">
        <span class="badge" :class="`tone-${draftBadge.tone}`" data-testid="device-draft-state">{{ draftBadge.text }}</span>
      </div>
    </header>

    <div class="active-summary" data-testid="active-device-summary" aria-label="已生效设备摘要">
      <div class="subhead">
        <h3 class="group-title">已生效设备摘要 <span class="tiny">来自服务端状态 · 只读 · 与草稿分离</span></h3>
        <span v-if="device?.known" class="tiny">读取于 {{ formatClock(scope.stateLoadedAt) }}</span>
      </div>

      <div v-if="!device || !device.known" class="empty-hint" data-testid="active-device-unknown">
        设备状态未知（未从服务端确认），因此没有可展示的已生效摘要。不会默认成 HEALTHY 或 STOPPED。
      </div>
      <template v-else>
        <div class="summary-line">
          <span class="state-badge" :class="`tone-${devInfo.tone}`" data-testid="active-device-state">
            <span class="state-code">{{ devInfo.code }}</span>
            <span class="state-label">{{ devInfo.label }}</span>
          </span>
          <span class="summary-msg">{{ device.message || '（无状态说明）' }}</span>
        </div>

        <div v-if="device.active" class="active-grid" data-testid="active-device-config">
          <div class="active-item">
            <span class="active-key">设备名</span>
            <span class="active-val">{{ device.active.device_name || '—' }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">AI 通道</span>
            <span class="active-val mono">{{ device.active.ai_channels || '—' }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">采样率</span>
            <span class="active-val mono">{{ formatNumber(device.active.sample_rate) }} Sa/s</span>
          </div>
          <div class="active-item">
            <span class="active-key">帧长度</span>
            <span class="active-val mono">{{ device.active.record_length }} 点 · {{ activeDurationText }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">采集模式</span>
            <span class="active-val">{{ acquisitionModeLabel(device.active.acquisition_mode) }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">接地方式</span>
            <span class="active-val">{{ device.active.terminal_config ? terminalLabel(device.active.terminal_config) : '—' }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">读取超时</span>
            <span class="active-val mono">{{ device.active.read_timeout ? `${device.active.read_timeout} s` : '—' }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">ART 触发源</span>
            <span class="active-val mono">{{ device.active.trigger_source || '—（未启用/不适用）' }}</span>
          </div>
          <div class="active-item">
            <span class="active-key">ART 触发斜率 / 电平</span>
            <span class="active-val mono">
              {{ device.active.trigger_slope ? slopeLabel(device.active.trigger_slope) : '—' }} /
              {{ device.active.trigger_source ? `${formatNumber(device.active.trigger_level)} V` : '—' }}
            </span>
          </div>
        </div>
        <div v-else class="empty-hint" data-testid="active-device-none">
          尚无已生效配置（尚未应用或设备尚未启动）。当前状态：{{ devInfo.code }} · {{ devInfo.label }}。
        </div>

        <p class="summary-foot">
          设备代次 {{ device.generation }} · 来源 {{ sourceLabel(device.source) || '未知' }} · 配置版本 v{{ device.config_revision }}。
          生效摘要为软件提交值，不代表硬件读回；配置是否真正生效以服务端状态与回执为准。
          <template v-if="device.source === 'simulator'"> 模拟模式下核心把摘要设备名记为“模拟器”，ART 专属字段留空属正常；草稿中的设备名等仅用于后续 ART 配置。</template>
          <template v-if="device.requires_attention"> 当前状态需要人工关注。</template>
        </p>
      </template>
    </div>

    <form class="draft-form" data-testid="device-draft-form" novalidate @submit.prevent="onApply">
      <fieldset class="form-fieldset" :disabled="pending || !scope.draftsReady">
        <legend class="sr-only">设备草稿（仅本地，未应用）</legend>

        <div v-if="scope.deviceLoadNotes.length" class="note-box" data-testid="device-load-notes">
          <strong>草稿回填提示：</strong>
          <ul>
            <li v-for="note in scope.deviceLoadNotes" :key="note">{{ note }}</li>
          </ul>
        </div>

        <div class="form-group">
          <h3 class="group-title">ART 参数 <span class="tiny">art_params · 完整 7 个字段</span></h3>
          <div class="form-grid">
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
                aria-describedby="ai-channels-hint"
                aria-required="true"
                @input="onAiChannelsInput"
              />
              <p id="ai-channels-hint" class="field-hint">
                连续 0-based 范围，如 ai0:15。channels_enabled 自动同步为 {{ channelsText }}。
              </p>
            </div>

            <div class="field">
              <label for="terminal-config">接地方式（terminal_config）</label>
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
              <p class="field-hint">范围 (0, 60] 秒。</p>
            </div>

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
                aria-describedby="art-trigger-hint"
                @input="onTriggerSourceInput"
              />
              <datalist id="art-trigger-options">
                <option v-for="ch in channels" :key="ch" :value="`ai${ch}`">{{ channelLabel(ch) }}</option>
              </datalist>
              <p id="art-trigger-hint" class="field-hint">
                连续模式必须属于启用通道（如 ai{{ channels.length ? channels[0] : '0' }}）或留空；有限模式可填写外部触发源，由权威路径校验。
              </p>
            </div>

            <div class="field">
              <label for="art-trigger-slope">ART 触发斜率</label>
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
              <label for="art-trigger-level">ART 触发电平 <span class="unit">V</span></label>
              <NumberInput
                id="art-trigger-level"
                v-model="scope.deviceDraft.params.trigger_level"
                data-testid="art-trigger-level"
                :step="0.1"
                placeholder="1.0"
              />
            </div>
          </div>
          <p v-if="triggerNote" class="note-inline" data-testid="trigger-auto-note" role="status">{{ triggerNote }}</p>
        </div>

        <div class="form-group">
          <h3 class="group-title">采集配置 <span class="tiny">DeviceConfig · 完整 10 个字段</span></h3>
          <div class="form-grid">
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
              <p class="field-hint">范围 (0, 250000] Sa/s。</p>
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
              <p class="field-hint">时长与记录长度联动；范围 (0, 60] 秒。</p>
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
              <p class="field-hint">整数，≥ 2 且不超过 采样率 × 60。</p>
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
                  {{ item === 'continuous' ? 'continuous · 连续（软件触发分帧）' : 'finite · 有限（硬件触发每帧重建）' }}
                </option>
              </select>
            </div>

            <div class="field">
              <label for="hw-trigger-source">硬件触发通道 <span class="tiny">config.trigger_source</span></label>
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
              <p class="field-hint">0–15 的整数；0 通常表示不启用有限硬件触发（由底层语义解释）。</p>
            </div>

            <div class="field">
              <label for="hw-trigger-slope">硬件触发斜率</label>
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
              <label for="hw-trigger-level">硬件触发电平 <span class="unit">V</span></label>
              <NumberInput
                id="hw-trigger-level"
                v-model="scope.deviceDraft.config.trigger_level"
                data-testid="hw-trigger-level"
                :step="0.1"
                placeholder="0.0"
              />
            </div>

            <div class="field field-wide">
              <span class="label-like">通道范围（channels_enabled）</span>
              <div class="readonly-box mono" data-testid="channels-enabled-summary">{{ channelsText }}</div>
              <p class="field-hint">
                由 AI 通道同步为连续 0-based 列表，不可独立编辑。应用/保存时会与 AI 通道一并写入完整 DeviceConfig。
              </p>
            </div>
          </div>
        </div>

        <details class="ranges-details" data-testid="channel-ranges">
          <summary>
            通道量程（vertical_ranges / channel_min_vals / channel_max_vals）
            <span class="tiny">{{ channels.length }} 路可编辑 · 已有数组条目保留，缺失按默认补齐</span>
          </summary>
          <div v-if="channels.length === 0" class="empty-hint">输入合法 AI 通道后显示通道量程。</div>
          <div v-else class="table-wrap">
            <table class="dense-table range-table">
              <caption class="sr-only">当前启用通道的垂直量程与电压上下限</caption>
              <thead>
                <tr>
                  <th scope="col">通道</th>
                  <th scope="col">垂直量程 vertical_ranges (V)</th>
                  <th scope="col">下限 channel_min_vals (V)</th>
                  <th scope="col">上限 channel_max_vals (V)</th>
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
          <p class="field-hint range-hint">
            默认量程：vertical_ranges 5 V、channel_min_vals −10 V、channel_max_vals 10 V。保留已加载数组中超出当前通道的条目，不做截断。
          </p>
        </details>

        <div v-if="!validation.ok" class="error-box" data-testid="device-validation" role="alert">
          <strong>设备草稿校验未通过（不会发送请求）：</strong>
          <ul>
            <li v-for="error in validation.errors" :key="error">{{ error }}</li>
          </ul>
        </div>
      </fieldset>

      <div class="action-row">
        <button
          type="submit"
          class="btn btn-primary"
          data-testid="apply-device"
          :disabled="pending || !scope.draftsReady || !validation.ok"
          :title="!validation.ok ? '请先修正设备草稿校验错误' : '显式应用当前设备草稿'"
        >
          <span v-if="pending" class="spinner" aria-hidden="true"></span>
          {{ pending ? '正在应用…' : '应用设备配置' }}
        </button>
        <span class="action-hint">
          显式写入：仅此按钮发送 <code>POST /api/device/apply</code>（完整 7 个 art_params + 10 个 DeviceConfig 字段）。
        </span>
      </div>
    </form>

    <div
      class="result-box"
      :class="`result-${feedback.phase}`"
      data-testid="apply-result"
      :data-phase="feedback.phase"
      role="status"
      aria-live="polite"
    >
      <template v-if="feedback.phase === 'idle'">
        <span class="result-idle">
          尚未在本页应用配置。应用成功后会刷新“已生效设备摘要”；草稿保持原样，不会被状态回填覆盖。
        </span>
      </template>
      <template v-else>
        <div class="result-head">
          <span class="result-badge">{{ phaseLabel }}</span>
          <span v-if="feedback.phase === 'pending'" class="result-meta mono" data-testid="apply-pending-request">
            请求 #{{ feedback.localRequestId }} · 等待应用结果…
          </span>
          <span v-else class="result-meta mono">
            <template v-if="feedback.requestId">请求 #{{ feedback.requestId }}</template>
            <template v-else-if="feedback.localRequestId">本地请求 #{{ feedback.localRequestId }}</template>
            <template v-if="feedback.changeId !== null"> · change #{{ feedback.changeId }}</template>
            <template v-if="feedback.outcome"> · outcome {{ feedback.outcome }}</template>
            <template v-if="feedback.errorCode"> · {{ feedback.errorCode }}</template>
            <template v-if="feedback.httpStatus !== null"> · HTTP {{ feedback.httpStatus }}</template>
          </span>
        </div>
        <p class="result-message">{{ feedback.message }}</p>
        <p v-if="feedback.phase === 'pending'" class="result-note">
          等待服务端完成回执；期间不重复发送，也不会自动重试写请求。回执到达后显示服务端请求编号。
        </p>
        <p v-if="feedback.phase === 'unknown'" class="result-note">
          已自动重读 GET /api/state；未自动重试应用请求。请根据最新设备状态与摘要判断是否需要再次显式应用。
        </p>
        <p v-if="feedback.phase === 'failed'" class="result-note">
          草稿保留且未被标记为已生效；请根据 message / outcome 修正草稿后再显式应用。
        </p>
      </template>
    </div>
  </section>
</template>
