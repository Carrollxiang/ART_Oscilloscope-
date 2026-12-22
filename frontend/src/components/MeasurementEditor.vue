<script setup lang="ts">
/**
 * 测量面板：
 *  - “已生效测量”只读展示 state.measurement（revision / specs / tag_versions）与匹配读数；
 *  - “测量草稿”可新增/修改/删除 Mean 行、清空，编辑不立即生效；
 *  - “提交测量”发送完整 specs 快照（只含 11 个 MeasurementSpec 字段；空数组可清空），
 *    只有 ok:true 且 outcome=applied 才显示已应用；未知结果只重读 state，不自动重试。
 */
import { computed, nextTick, ref } from 'vue';
import NumberInput from './NumberInput.vue';
import {
  CHANNEL_LIMIT,
  MAX_MEASUREMENT_ROWS,
  isMeanFeature,
  type MeasurementDraftRow,
} from '../drafts';
import {
  activeFitted,
  activeFittedAgeMs,
  activeSpecs,
  addMeasurementRow,
  clearMeasurementDraft,
  loadActiveMeasurementsIntoDraft,
  measurementDraftMatchesActive,
  measurementValidation,
  readingForTag,
  removeMeasurementRow,
  scope,
  submitMeasurements,
  type TagReading,
} from '../store';
import {
  channelLabel,
  channelOptionLabel,
  formatAgeSeconds,
  formatNumber,
  formatReading,
  sourceLabel,
  type Tone,
} from '../format';

const validation = computed(() => measurementValidation.value);
const pending = computed(() => scope.measurementFeedback.phase === 'pending');
const feedback = computed(() => scope.measurementFeedback);
const meas = computed(() => scope.state?.measurement ?? null);
const fitted = computed(() => activeFitted.value);
const rows = computed(() => scope.measurementDraft);
const addError = ref('');

interface ActiveRowView {
  spec: (typeof activeSpecs.value)[number];
  reading: TagReading;
  version: number | null;
}

const activeRows = computed<ActiveRowView[]>(() =>
  activeSpecs.value.map((spec) => ({
    spec,
    reading: readingForTag(spec.tag),
    version: meas.value?.tag_versions[spec.tag] ?? null,
  })),
);

const hasNonMeanActive = computed(() =>
  activeSpecs.value.some((spec) => !isMeanFeature(spec.feature)),
);
const hasLockedDraftRows = computed(() =>
  rows.value.some((row) => row.locked),
);

const readingMeta = computed(() => {
  const f = fitted.value;
  const st = scope.state;
  if (!f || !st || !st.measurement.known || !st.device.known) return '';
  const parts = [
    `读数帧 #${f.sequence_num}`,
    `代次 ${f.device_generation}`,
    `measurement revision v${f.measurement_revision}`,
    `来源 ${sourceLabel(f.source)}`,
    `帧龄 ${formatAgeSeconds((activeFittedAgeMs.value ?? 0) / 1000)}`,
    `管线延迟 ${formatNumber(f.pipeline_latency_ms, 2)} ms`,
  ];
  return parts.join(' · ');
});

const draftBadge = computed<{ text: string; tone: Tone }>(() => {
  if (!scope.draftsReady) return { text: '读取中', tone: 'idle' };
  if (pending.value) return { text: '提交中…', tone: 'info' };
  if (!validation.value.ok) return { text: '草稿有校验错误', tone: 'danger' };
  const match = measurementDraftMatchesActive.value;
  if (match === true) return { text: '草稿与已生效一致', tone: 'ok' };
  if (match === false) return { text: '草稿有未提交更改', tone: 'warn' };
  return { text: '已生效状态未知，无法比较', tone: 'unknown' };
});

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

const canSubmit = computed(
  () => scope.draftsReady && !pending.value && validation.value.ok,
);

const submitDisabledReason = computed(() => {
  if (!scope.draftsReady) return '草稿尚未读取完成';
  if (pending.value) return '上一次提交仍在等待结果';
  if (!validation.value.ok) return '请先修正测量草稿校验错误';
  return '';
});

function rowErrors(row: MeasurementDraftRow): string[] {
  return validation.value.rowErrors[row.key] ?? [];
}
function rowErrorId(row: MeasurementDraftRow): string {
  return `measurement-row-error-${row.key}`;
}
function validChannelNumber(value: number): boolean {
  return Number.isInteger(value) && value >= 0 && value < CHANNEL_LIMIT;
}

function windowText(spec: { start_ms: number; end_ms: number }): string {
  if (!Number.isFinite(spec.start_ms) || !Number.isFinite(spec.end_ms)) return '—';
  const start = `${formatNumber(spec.start_ms, 3)} ms`;
  const end = spec.end_ms === 0 ? '帧尾' : `${formatNumber(spec.end_ms, 3)} ms`;
  return `${start} – ${end}`;
}

function featureDisplay(feature: string): string {
  return feature.trim() || '—';
}

function onChannelChange(row: MeasurementDraftRow, event: Event): void {
  const value = Number((event.target as HTMLSelectElement).value);
  row.spec.channel = Number.isFinite(value) ? value : Number.NaN;
}

function setRowNumber(row: MeasurementDraftRow, field: 'start_ms' | 'end_ms', value: number | null): void {
  row.spec[field] = value === null || !Number.isFinite(value) ? Number.NaN : value;
}

async function onAdd(): Promise<void> {
  if (pending.value) return;
  if (rows.value.length >= MAX_MEASUREMENT_ROWS) {
    addError.value = `测量草稿最多 ${MAX_MEASUREMENT_ROWS} 条；请先删除或清空部分行。`;
    return;
  }
  addError.value = '';
  const ok = addMeasurementRow();
  if (!ok) {
    addError.value = '当前无法新增测量草稿（提交进行中或达到上限）。';
    return;
  }
  await nextTick();
  const index = rows.value.length - 1;
  const input = document.querySelector<HTMLInputElement>(`[data-testid="measurement-tag-${index}"]`);
  input?.focus();
  input?.select();
}

function onRemove(row: MeasurementDraftRow): void {
  if (pending.value) return;
  removeMeasurementRow(row.key);
  addError.value = '';
}

function onClear(): void {
  if (pending.value) return;
  clearMeasurementDraft();
  addError.value = '';
}

function onLoadActive(): void {
  if (pending.value) return;
  loadActiveMeasurementsIntoDraft();
  addError.value = '';
}

async function onSubmit(): Promise<void> {
  if (!canSubmit.value) return;
  addError.value = '';
  await submitMeasurements();
}
</script>

<template>
  <section class="panel" data-testid="measurement-panel" aria-labelledby="measurement-title">
    <header class="panel-head">
      <div class="panel-heading">
        <span class="section-index" aria-hidden="true">03</span>
        <div>
          <h2 id="measurement-title" class="panel-title">测量与 Mean 编辑 <span class="title-sub">草稿 → 完整快照提交</span></h2>
          <p class="panel-desc">
            已生效测量与当前读数来自服务端权威状态；下方草稿仅本地编辑，点击“提交测量”才发送完整 specs 快照（只含 MeasurementSpec 字段）。当前读数只与匹配“设备代次 + measurement revision”的测量快照配对。
          </p>
        </div>
      </div>
      <div class="panel-badges">
        <span class="badge" data-testid="active-measurement-revision">
          已生效 revision {{ meas?.known ? `v${meas.revision}` : '未知' }}
        </span>
        <span class="badge" :class="`tone-${draftBadge.tone}`" data-testid="measurement-draft-state">
          {{ draftBadge.text }}
        </span>
      </div>
    </header>

    <!-- 已生效测量 -->
    <div class="measure-block" aria-labelledby="active-measurements-heading">
      <div class="subhead">
        <h3 id="active-measurements-heading" class="group-title">
          已生效测量 <span class="tiny">服务端权威 · 只读 · 含当前读数 / 无效原因</span>
        </h3>
        <span v-if="fitted" class="tiny mono" data-testid="reading-meta">{{ readingMeta }}</span>
        <span v-else class="tiny">尚无匹配当前代次与 revision 的读数快照</span>
      </div>

      <div v-if="!scope.bootDone || !scope.state" class="empty-hint" data-testid="active-measurements-unknown">
        尚未获得服务端状态；不会把未知默认为空列表或健康读数。
      </div>
      <div v-else-if="!meas || !meas.known" class="empty-hint" data-testid="active-measurements-unknown">
        测量状态未知（未获服务端确认）；不会默认为空列表或健康读数。
      </div>
      <div v-else-if="activeRows.length === 0" class="empty-hint" data-testid="active-measurements-empty">
        尚无已生效测量。可在下方草稿新增 Mean 后点击“提交测量”；提交空数组会清空已生效测量。
        <span v-if="fitted" class="tiny">（当前 revision v{{ meas.revision }}，读数帧 #{{ fitted.sequence_num }}）</span>
      </div>
      <div v-else class="table-wrap">
        <table class="data-table" data-testid="active-measurements" aria-label="已生效测量列表">
          <caption class="sr-only">
            已生效测量规格（revision {{ meas.revision }}）及其当前读数或无效原因
          </caption>
          <thead>
            <tr>
              <th scope="col">标签 / 说明</th>
              <th scope="col">通道</th>
              <th scope="col">特征</th>
              <th scope="col">时间窗</th>
              <th scope="col">当前读数</th>
              <th scope="col">定义版本</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in activeRows"
              :key="row.spec.tag"
              :data-testid="`active-measurement-${row.spec.tag}`"
              :data-tag="row.spec.tag"
            >
              <td>
                <div class="tag-cell">
                  <span class="tag-name mono">{{ row.spec.tag }}</span>
                  <span v-if="row.spec.semantic" class="tag-semantic">{{ row.spec.semantic }}</span>
                </div>
              </td>
              <td class="mono">
                {{ row.spec.feature.trim().toLowerCase() === 'ratio' ? '—' : channelLabel(row.spec.channel) }}
              </td>
              <td>
                <span class="feature-badge" :class="{ 'feature-other': !isMeanFeature(row.spec.feature) }">
                  {{ featureDisplay(row.spec.feature) }}
                </span>
              </td>
              <td class="mono">
                {{ row.spec.feature.trim().toLowerCase() === 'ratio' ? '—' : windowText(row.spec) }}
              </td>
              <td>
                <span
                  v-if="row.reading.kind === 'value'"
                  class="reading-value mono"
                  :data-testid="`reading-${row.spec.tag}`"
                  data-reading-state="value"
                >
                  {{ formatReading(row.reading.value, row.spec.feature) }}
                </span>
                <span
                  v-else-if="row.reading.kind === 'invalid'"
                  class="reading-invalid"
                  :data-testid="`reading-${row.spec.tag}`"
                  data-reading-state="invalid"
                >
                  <span class="invalid-tag">无效</span>
                  <span :data-testid="`invalid-reason-${row.spec.tag}`">{{ row.reading.reason }}</span>
                </span>
                <span
                  v-else
                  class="reading-waiting"
                  :data-testid="`reading-${row.spec.tag}`"
                  data-reading-state="waiting"
                >
                  等待本版本读数…
                </span>
              </td>
              <td class="mono tiny">
                <span v-if="row.version !== null" :title="`该 tag 最近一次定义变更的 revision：${row.version}`">v{{ row.version }}</span>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="hasNonMeanActive" class="field-hint">
        已生效列表中的非 Mean 项（如 Ratio / Vpp）只读展示读数；第一阶段不提供其编辑入口，也不提供 Ratio / 趋势界面。
      </p>
      <p v-if="!fitted && meas?.known && activeRows.length > 0" class="field-hint">
        读数区保持空态直到收到匹配当前代次的设备帧与当前 revision 的测量结果；旧代次/旧 revision 读数已被忽略，不会用旧值填充。
      </p>
    </div>

    <!-- 测量草稿 -->
    <div class="measure-block draft-measure-block" aria-labelledby="measurement-draft-heading">
      <div class="subhead">
        <h3 id="measurement-draft-heading" class="group-title">
          测量草稿 <span class="tiny">本地未生效 · Mean 可编辑 · {{ rows.length }} 条</span>
        </h3>
        <span class="tiny">编辑不会立即生效；提交时才发送完整快照</span>
      </div>

      <div class="draft-toolbar">
        <button
          type="button"
          class="btn btn-secondary"
          data-testid="measurement-add"
          :disabled="pending || !scope.draftsReady || rows.length >= MAX_MEASUREMENT_ROWS"
          title="新增一条 Mean 草稿（整帧默认窗口：0 – 0 ms，0 表示帧尾）"
          @click="onAdd"
        >
          ＋ 新增 Mean
        </button>
        <button
          type="button"
          class="btn btn-secondary"
          data-testid="measurement-load-active"
          :disabled="pending || !scope.state?.measurement?.known || activeRows.length === 0"
          title="把当前已生效测量复制为草稿（仅本地，不发送请求）"
          @click="onLoadActive"
        >
          用已生效测量替换草稿
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-danger-ghost"
          data-testid="measurement-clear"
          :disabled="pending || rows.length === 0"
          title="清空本地草稿列表；不会立即生效，需再点击“提交测量”发送空数组清空已生效测量"
          @click="onClear"
        >
          清空草稿
        </button>
        <span class="toolbar-spacer"></span>
        <button
          type="button"
          class="btn btn-primary"
          data-testid="measurement-submit"
          :disabled="!canSubmit"
          :title="submitDisabledReason || '发送完整 specs 快照（可空数组清空）'"
          @click="onSubmit"
        >
          <span v-if="pending" class="spinner" aria-hidden="true"></span>
          {{ pending ? '正在提交…' : '提交测量' }}
        </button>
      </div>
      <p v-if="submitDisabledReason" class="field-hint" data-testid="measurement-submit-hint">
        提交按钮当前不可用：{{ submitDisabledReason }}。
      </p>
      <p v-if="addError" class="note-inline note-warn" data-testid="measurement-add-note" role="status">{{ addError }}</p>

      <div v-if="rows.length === 0" class="empty-hint" data-testid="measurement-draft-empty">
        草稿为空。点击“新增 Mean”添加一行；若要清空已生效测量，在草稿为空时点击“提交测量”（发送空数组）。
      </div>
      <div
        v-else
        class="table-wrap draft-table-wrap"
        data-testid="measurement-draft-rows"
        role="region"
        aria-label="测量草稿编辑表（窄屏可横向滚动）"
        tabindex="0"
      >
        <div class="draft-grid draft-grid-head" aria-hidden="true">
          <span>标签 tag <span class="req">*</span></span>
          <span>显示名 <span class="tiny">仅草稿</span></span>
          <span>通道 <span class="req">*</span></span>
          <span>起始 ms <span class="req">*</span></span>
          <span>结束 ms <span class="req">*</span></span>
          <span>特征</span>
          <span>说明 semantic</span>
          <span>操作</span>
        </div>
        <fieldset class="draft-fieldset" :disabled="pending || !scope.draftsReady">
          <legend class="sr-only">测量草稿行（提交等待期间锁定）</legend>
          <div
            v-for="(row, index) in rows"
            :key="row.key"
            class="draft-row-group"
            :data-testid="`measurement-row-${index}`"
            :data-locked="row.locked ? 'true' : 'false'"
            role="group"
            :aria-label="`第 ${index + 1} 行测量草稿${row.locked ? '（非 Mean，只读保留）' : ''}`"
          >
            <div class="draft-grid" :class="{ 'is-locked': row.locked }">
              <!-- 标签 -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-tag-${index}`">第 {{ index + 1 }} 行标签 tag</label>
                  <input
                    :id="`measurement-tag-${index}`"
                    v-model="row.spec.tag"
                    class="input mono"
                    type="text"
                    :data-testid="`measurement-tag-${index}`"
                    placeholder="mean1"
                    autocomplete="off"
                    spellcheck="false"
                    :aria-describedby="rowErrors(row).length ? rowErrorId(row) : undefined"
                    :aria-invalid="rowErrors(row).length ? 'true' : undefined"
                  />
                </template>
                <span v-else class="locked-text mono">{{ row.spec.tag || '—' }}</span>
              </div>

              <!-- 显示名 -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-name-${index}`">第 {{ index + 1 }} 行显示名（仅保存到配置草稿）</label>
                  <input
                    :id="`measurement-name-${index}`"
                    v-model="row.name"
                    class="input"
                    type="text"
                    :data-testid="`measurement-name-${index}`"
                    placeholder="可选显示名"
                    autocomplete="off"
                  />
                </template>
                <span v-else class="locked-text">{{ row.name || '—' }}</span>
              </div>

              <!-- 通道 -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-channel-${index}`">第 {{ index + 1 }} 行通道（0-based）</label>
                  <select
                    :id="`measurement-channel-${index}`"
                    class="input"
                    :value="String(row.spec.channel)"
                    :data-testid="`measurement-channel-${index}`"
                    @change="onChannelChange(row, $event)"
                  >
                    <option v-if="!validChannelNumber(row.spec.channel)" :value="String(row.spec.channel)">
                      未识别通道：{{ formatNumber(row.spec.channel) }}
                    </option>
                    <option v-for="ch in CHANNEL_LIMIT" :key="ch - 1" :value="String(ch - 1)">
                      {{ channelOptionLabel(ch - 1) }}
                    </option>
                  </select>
                </template>
                <span v-else class="locked-text mono">{{ validChannelNumber(row.spec.channel) ? channelLabel(row.spec.channel) : '—' }}</span>
              </div>

              <!-- 起始 -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-start-${index}`">第 {{ index + 1 }} 行起始时间（毫秒）</label>
                  <NumberInput
                    :id="`measurement-start-${index}`"
                    :model-value="Number.isFinite(row.spec.start_ms) ? row.spec.start_ms : null"
                    :data-testid="`measurement-start-${index}`"
                    :min="0"
                    :step="1"
                    placeholder="0"
                    :aria-describedby="rowErrors(row).length ? rowErrorId(row) : undefined"
                    :aria-invalid="rowErrors(row).length ? 'true' : undefined"
                    @update:model-value="(value) => setRowNumber(row, 'start_ms', value)"
                  />
                </template>
                <span v-else class="locked-text mono">{{ formatNumber(row.spec.start_ms, 3) }} ms</span>
              </div>

              <!-- 结束 -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-end-${index}`">第 {{ index + 1 }} 行结束时间（毫秒，0 表示帧尾）</label>
                  <NumberInput
                    :id="`measurement-end-${index}`"
                    :model-value="Number.isFinite(row.spec.end_ms) ? row.spec.end_ms : null"
                    :data-testid="`measurement-end-${index}`"
                    :min="0"
                    :step="1"
                    placeholder="0（帧尾）"
                    :aria-describedby="rowErrors(row).length ? rowErrorId(row) : undefined"
                    :aria-invalid="rowErrors(row).length ? 'true' : undefined"
                    @update:model-value="(value) => setRowNumber(row, 'end_ms', value)"
                  />
                </template>
                <span v-else class="locked-text mono">{{ row.spec.end_ms === 0 ? '帧尾' : `${formatNumber(row.spec.end_ms, 3)} ms` }}</span>
              </div>

              <!-- 特征 -->
              <div class="cell">
                <span class="feature-badge" :class="{ 'feature-other': row.locked }">{{ featureDisplay(row.spec.feature) }}</span>
                <span v-if="row.locked" class="tiny locked-note">只读保留</span>
              </div>

              <!-- semantic -->
              <div class="cell">
                <template v-if="!row.locked">
                  <label class="sr-only" :for="`measurement-semantic-${index}`">第 {{ index + 1 }} 行说明 semantic</label>
                  <input
                    :id="`measurement-semantic-${index}`"
                    v-model="row.spec.semantic"
                    class="input"
                    type="text"
                    :data-testid="`measurement-semantic-${index}`"
                    placeholder="可选说明"
                    autocomplete="off"
                  />
                </template>
                <span v-else class="locked-text">{{ row.spec.semantic || '—' }}</span>
              </div>

              <!-- 操作 -->
              <div class="cell cell-actions">
                <button
                  type="button"
                  class="btn btn-ghost btn-danger-ghost btn-sm"
                  :data-testid="`measurement-delete-${index}`"
                  :disabled="pending"
                  :aria-label="`删除第 ${index + 1} 行测量草稿${row.spec.tag ? `（${row.spec.tag}）` : ''}`"
                  title="从草稿中删除该行（不会立即生效，需再提交测量）"
                  @click="onRemove(row)"
                >
                  删除
                </button>
              </div>
            </div>

            <p
              v-if="rowErrors(row).length"
              :id="rowErrorId(row)"
              class="row-error"
              :data-testid="`measurement-row-error-${index}`"
            >
              <span class="row-error-mark" aria-hidden="true">!</span>
              {{ rowErrors(row).join('；') }}
            </p>
            <p v-if="row.locked" class="row-locked-note">
              非 Mean 项（{{ featureDisplay(row.spec.feature) }}）在第一阶段只读保留并随完整快照提交，不可在此编辑；可用删除/清空移除。
            </p>
          </div>
        </fieldset>
      </div>

      <p class="field-hint">
        结束时间填 <code>0</code> 表示到帧尾；否则须大于起始时间。新增行默认 <code>start_ms=0, end_ms=0</code>（整帧）。显示名只写入配置草稿，提交运行时会被剥离。
      </p>

      <div v-if="!validation.ok" class="error-box" data-testid="measurement-validation" role="alert">
        <strong>测量草稿校验未通过（不会发送请求）：</strong>
        <ul>
          <li v-for="error in validation.errors" :key="error">{{ error }}</li>
        </ul>
      </div>
      <div v-else-if="validation.warnings.length" class="warn-box" data-testid="measurement-warnings" role="status">
        <strong>提示（不阻止提交，由核心裁决实际有效性）：</strong>
        <ul>
          <li v-for="warning in validation.warnings" :key="warning">{{ warning }}</li>
        </ul>
      </div>
      <p v-if="hasLockedDraftRows" class="field-hint">
        草稿中包含非 Mean 项：它们以只读方式保留并随完整快照一并提交；第一阶段不提供其参数编辑。
      </p>
    </div>

    <!-- 提交回执 -->
    <div
      class="result-box"
      :class="`result-${feedback.phase}`"
      data-testid="measurement-status"
      :data-phase="feedback.phase"
      role="status"
      aria-live="polite"
    >
      <template v-if="feedback.phase === 'idle'">
        <span class="result-idle">
          尚未提交测量快照。编辑草稿不会生效；点击“提交测量”后，只有回执 ok:true 且 outcome=applied 才会显示已应用并刷新已生效列表。
        </span>
      </template>
      <template v-else>
        <div class="result-head">
          <span class="result-badge">{{ phaseLabel }}</span>
          <span v-if="feedback.phase === 'pending'" class="result-meta mono" data-testid="measurement-pending-request">
            请求 #{{ feedback.localRequestId }} · 等待结果…
          </span>
          <span v-else class="result-meta mono">
            <template v-if="feedback.requestId">请求 #{{ feedback.requestId }}</template>
            <template v-else-if="feedback.localRequestId">本地请求 #{{ feedback.localRequestId }}</template>
            <template v-if="feedback.changeId !== null"> · change #{{ feedback.changeId }}</template>
            <template v-if="feedback.outcome"> · outcome {{ feedback.outcome }}</template>
            <template v-if="feedback.revision !== null && feedback.revision !== undefined"> · revision v{{ feedback.revision }}</template>
            <template v-if="feedback.errorCode"> · {{ feedback.errorCode }}</template>
            <template v-if="feedback.httpStatus !== null"> · HTTP {{ feedback.httpStatus }}</template>
          </span>
        </div>
        <p class="result-message">{{ feedback.message }}</p>
        <p v-if="feedback.phase === 'pending'" class="result-note">
          等待服务端完成回执；期间锁定测量草稿输入，不重复发送，也不会自动重试写请求。回执到达后显示服务端请求编号。
        </p>
        <p v-if="feedback.phase === 'unknown'" class="result-note">
          已自动重读 GET /api/state；未自动重试提交。请以最新已生效 revision 与草稿对比后决定是否再次显式提交。
        </p>
        <p v-if="feedback.phase === 'failed'" class="result-note">
          草稿保留且未标记为已生效；请根据 message / outcome 调整后重新显式提交。
        </p>
      </template>
    </div>
  </section>
</template>
