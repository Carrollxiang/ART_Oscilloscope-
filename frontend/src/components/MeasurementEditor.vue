<script setup lang="ts">
/**
 * 测量面板（第二阶段全功能）：
 *  - “已生效测量”只读展示 state.measurement（revision / specs / tag_versions）与匹配读数；
 *  - “测量草稿”支持全部标量特征 Vpp/Vmax/Vmin/Mean + Ratio 的新增/编辑/删除/清空/完整快照提交；
 *    Mean 可编辑 plateau_check / plateau_abs_v / plateau_rel（UI 输入百分比，提交为比例）；
 *    Ratio 编辑 numerator_tag / denominator_tag（仅本快照内可用的标量 tag，不能自引用/相同）；
 *  - 单行选择：点击草稿/已生效行、窗口标签或画布窗口仅选中；只有选中草稿标量行并“解锁编辑窗口”
 *    才可拖动窗口；定位按钮/双击行显式缩放；“仅选中”不改视野；
 *  - 平台告警：当前 generation+revision 快照的 plateau_quality.exceeded 以非模态列表显示，
 *    同 tag 30 秒内不重复提醒，不暂停 worker、不清测量值、不依赖新帧。
 */
import { computed, nextTick, ref, watch } from 'vue';
import { desk, displayName, openTool, selectActive, subscriptions } from '../workspace';
import NumberInput from './NumberInput.vue';
import {
  CHANNEL_LIMIT,
  MAX_MEASUREMENT_ROWS,
  MEASUREMENT_FEATURES,
  isMeanFeature,
  isKnownFeature,
  isRatioFeature,
  type MeasurementDraftRow,
} from '../drafts';
import {
  activeFitted,
  activeFittedAgeMs,
  activeSpecs,
  addMeasurementRow,
  canEditSelectedWindow,
  clearMeasurementDraft,
  commitWindowNumericEdit,
  ensureSelectionValid,
  loadActiveMeasurementsIntoDraft,
  locateMeasurement,
  measurementDraftMatchesActive,
  measurementValidation,
  readingForTag,
  removeMeasurementRow,
  scope,
  selectMeasurementTag,
  submitMeasurements,
  toggleWindowEdit,
  type TagReading,
} from '../store';
import {
  channelColor,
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

const selectedTag = computed(() => scope.selectedMeasurementTag);
const windowUnlocked = computed(() => scope.windowEditUnlocked);
const canUnlock = computed(() => canEditSelectedWindow());

interface ActiveRowView {
  spec: (typeof activeSpecs.value)[number];
  reading: TagReading;
  version: number | null;
  color: string;
  ratio: boolean;
  workerIds: string[];
}

const activeRows = computed<ActiveRowView[]>(() =>
  activeSpecs.value.map((spec) => ({
    spec,
    reading: readingForTag(spec.tag),
    version: meas.value?.tag_versions[spec.tag] ?? null,
    color: isRatioFeature(spec.feature) ? 'var(--violet)' : channelColor(spec.channel),
    ratio: isRatioFeature(spec.feature),
    workerIds: subscriptions.value.get(spec.tag)?.map(w => w.worker_id) ?? [],
  })),
);

const readingMeta = computed(() => {
  const f = fitted.value;
  const st = scope.state;
  if (!f || !st || !st.measurement.known || !st.device.known) return '';
  const parts = [
    `读数帧 #${f.sequence_num}`,
    `代次 ${f.device_generation}`,
    `测量 v${f.measurement_revision}`,
    `来源 ${sourceLabel(f.source)}`,
    `帧龄 ${formatAgeSeconds((activeFittedAgeMs.value ?? 0) / 1000)}`,
    `延迟 ${formatNumber(f.pipeline_latency_ms, 2)} ms`,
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

const canSubmit = computed(() => scope.draftsReady && !pending.value && validation.value.ok);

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

function rowIsRatio(row: MeasurementDraftRow): boolean {
  return isRatioFeature(row.spec.feature);
}
function rowIsMean(row: MeasurementDraftRow): boolean {
  return isMeanFeature(row.spec.feature);
}
function rowColor(row: MeasurementDraftRow): string {
  return rowIsRatio(row) ? 'var(--violet)' : channelColor(row.spec.channel);
}
function isRowSelected(row: MeasurementDraftRow): boolean {
  const tag = row.spec.tag.trim();
  return tag !== '' && selectedTag.value === tag;
}
function isActiveSelected(tag: string): boolean {
  return selectedTag.value === tag;
}
function featureOptionsFor(row: MeasurementDraftRow): string[] {
  const list: string[] = [...MEASUREMENT_FEATURES];
  const current = row.spec.feature.trim();
  if (current && !list.includes(current)) list.unshift(current);
  return list;
}
function featureOptionValue(feature: string): string {
  // 识别已知特征的大小写不敏感写法，保持提交值规范为 Vpp/Vmax/Vmin/Mean/Ratio。
  const lower = feature.trim().toLowerCase();
  for (const option of MEASUREMENT_FEATURES) {
    if (option.toLowerCase() === lower) return option;
  }
  return feature;
}

/* ── Ratio 引用选项：仅本快照内可用的标量测量 tag（排除自身；不能自引用/相同） ── */
interface TagChoice {
  tag: string;
  label: string;
}

function scalarTagChoices(row: MeasurementDraftRow): TagChoice[] {
  const seen = new Set<string>();
  const out: TagChoice[] = [];
  const selfTag = row.spec.tag.trim();
  for (const other of rows.value) {
    if (other.key === row.key) continue;
    if (isRatioFeature(other.spec.feature)) continue;
    const tag = other.spec.tag.trim();
    if (!tag || tag === selfTag || seen.has(tag)) continue;
    seen.add(tag);
    const name = other.name.trim();
    out.push({ tag, label: name ? `${tag} · ${name}` : tag });
  }
  return out;
}
function ratioCurrentInvalid(row: MeasurementDraftRow, value: string): boolean {
  if (!value) return false;
  return !scalarTagChoices(row).some((choice) => choice.tag === value);
}

/* ── 草稿编辑事件（只改本地草稿；写请求只在显式提交/窗口编辑结束时发送） ── */

function onRowClick(row: MeasurementDraftRow): void {
  const tag = row.spec.tag.trim();
  if (tag) selectMeasurementTag(tag, 'draft');
}

function onTagEdited(row: MeasurementDraftRow): void {
  // tag 被改名后，若旧选中 tag 已不存在则清除选中（避免高亮悬空）。
  ensureSelectionValid();
  void row;
}

function onFeatureChange(row: MeasurementDraftRow, event: Event): void {
  const next = (event.target as HTMLSelectElement).value;
  row.spec.feature = next;
  if (isRatioFeature(next)) {
    row.spec.channel = 0;
    row.spec.start_ms = 0;
    row.spec.end_ms = 0;
  } else {
    row.spec.numerator_tag = '';
    row.spec.denominator_tag = '';
  }
  ensureSelectionValid();
}

function onRatioRefChange(row: MeasurementDraftRow, field: 'numerator_tag' | 'denominator_tag', event: Event): void {
  row.spec[field] = (event.target as HTMLSelectElement).value;
}

function onChannelChange(row: MeasurementDraftRow, event: Event): void {
  const value = Number((event.target as HTMLSelectElement).value);
  row.spec.channel = Number.isFinite(value) ? value : Number.NaN;
}

function setRowNumber(row: MeasurementDraftRow, field: 'start_ms' | 'end_ms', value: number | null): void {
  row.spec[field] = value === null || !Number.isFinite(value) ? Number.NaN : value;
}

/** 数字起止输入结束（change/blur 的 commit）：解锁且选中该草稿行时只自动提交一次。 */
function onWindowNumericCommit(row: MeasurementDraftRow): void {
  void commitWindowNumericEdit(row.spec.tag);
}

function onPlateauAbs(row: MeasurementDraftRow, value: number | null): void {
  row.spec.plateau_abs_v = value === null || !Number.isFinite(value) ? Number.NaN : value;
}

function onPlateauCheck(row: MeasurementDraftRow, event: Event): void {
  row.spec.plateau_check = (event.target as HTMLInputElement).checked;
}

function plateauRelPercent(row: MeasurementDraftRow): number | null {
  if (typeof row.spec.plateau_rel !== 'number' || !Number.isFinite(row.spec.plateau_rel)) return null;
  return Number((row.spec.plateau_rel * 100).toFixed(6));
}

function onPlateauRelPercent(row: MeasurementDraftRow, value: number | null): void {
  row.spec.plateau_rel =
    value === null || !Number.isFinite(value) ? Number.NaN : Number((value / 100).toFixed(9));
}

function onLocate(row: MeasurementDraftRow): void {
  const tag = row.spec.tag.trim();
  if (tag) locateMeasurement(tag, 'draft');
}

function onRowDblClick(row: MeasurementDraftRow, event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target && target.closest('input, select, button, textarea, a, label')) return;
  onLocate(row);
}

function openSubscription(tag: string, workerId: string): void {
  desk.workerId = workerId;
  selectActive(tag);
  openTool('feedback');
}

function chooseSubscription(tag: string, event: Event): void {
  const menu = event.currentTarget as HTMLSelectElement;
  openSubscription(tag, menu.value);
  menu.value = '';
}

function onActiveRowClick(tag: string): void {
  selectActive(tag);
}

function onActiveRowDblClick(tag: string, event: MouseEvent): void {
  const target = event.target as HTMLElement | null;
  if (target && target.closest('button, a')) return;
  locateMeasurement(tag);
}

function onToggleWindowEdit(): void {
  toggleWindowEdit();
}

async function onAdd(): Promise<void> {
  if (pending.value) return;
  if (rows.value.length >= MAX_MEASUREMENT_ROWS) {
    addError.value = `测量草稿最多 ${MAX_MEASUREMENT_ROWS} 条；请先删除或清空部分行。`;
    return;
  }
  addError.value = '';
  const ok = addMeasurementRow('Mean');
  if (!ok) {
    addError.value = '当前无法新增测量草稿（提交进行中或达到上限）。';
    return;
  }
  await nextTick();
  const index = rows.value.length - 1;
  const input = draftList.value?.querySelector<HTMLInputElement>(`[data-testid="measurement-tag-${index}"]`);
  input?.focus();
  input?.select();
}

async function onAddRatio(): Promise<void> {
  if (pending.value) return;
  if (rows.value.length >= MAX_MEASUREMENT_ROWS) {
    addError.value = `测量草稿最多 ${MAX_MEASUREMENT_ROWS} 条；请先删除或清空部分行。`;
    return;
  }
  addError.value = '';
  const ok = addMeasurementRow('Ratio');
  if (!ok) {
    addError.value = '当前无法新增测量草稿（提交进行中或达到上限）。';
    return;
  }
  await nextTick();
  const index = rows.value.length - 1;
  const input = draftList.value?.querySelector<HTMLInputElement>(`[data-testid="measurement-tag-${index}"]`);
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

const activeList = ref<HTMLElement>();
const draftList = ref<HTMLElement>();
const query = ref('');
const filteredRows = computed(() => {
  const pattern = query.value.toLowerCase().trim();
  return pattern ? activeRows.value.filter(({ spec, workerIds }) =>
    [spec.tag, displayName(spec.tag), spec.semantic, spec.feature, isRatioFeature(spec.feature) ? '' : channelLabel(spec.channel), ...workerIds]
      .some(text => text.toLowerCase().includes(pattern)),
  ) : activeRows.value;
});

// 双向定位只改变各表自身的滚动位置，避免把主波形滚出视口。
function revealRow(list: HTMLElement | undefined): void {
  const row = list?.querySelector<HTMLElement>('[data-selected=true]');
  if (!list || !row) return;
  const box = list.getBoundingClientRect();
  const bounds = row.getBoundingClientRect();
  const top = box.top + (list.querySelector('thead, .draft-columns')?.clientHeight ?? 0);
  if (bounds.top < top) list.scrollTop -= top - bounds.top;
  else if (bounds.bottom > box.bottom) list.scrollTop += bounds.bottom - box.bottom;
}

watch([selectedTag, () => desk.tool, () => scope.selectionOrigin, () => !query.value], ([tag, tool, origin], previous) => {
  if (tool !== 'measurements') return;
  // 从草稿、窗口或任务页显式定位，解除会遮住目标的旧筛选。输入搜索词时保持筛选。
  if (query.value && tag && (tag !== previous[0] || tool !== previous[1] || origin !== previous[2])
      && activeRows.value.some(row => row.spec.tag === tag) && !filteredRows.value.some(row => row.spec.tag === tag)) {
    query.value = '';
  }
  void nextTick(() => {
    revealRow(activeList.value);
    revealRow(draftList.value);
  });
}, { flush: 'post' });
</script>

<template>
  <div class="measurement-panel" data-testid="measurement-panel">
    <article class="surface tool-pane active-measures">
      <header class="instrument-bar grain">
        <h2>已生效测量</h2>
        <span class="quiet" data-testid="active-measurement-revision">{{ meas?.known ? 'v' + meas.revision + ' · ' + activeRows.length + ' 项' : '未知' }}</span>
        <span class="grow"></span>
        <input v-model="query" type="search" class="input measure-search" placeholder="标签、名称、通道或任务" aria-label="查找已生效测量" data-testid="measurement-search" />
      </header>
      <div ref="activeList" class="scroll-pane">
        <p v-if="!scope.bootDone || !meas?.known" class="empty-note" data-testid="active-measurements-unknown">尚未取得已生效测量。</p>
        <p v-else-if="!activeRows.length" class="empty-note" data-testid="active-measurements-empty">尚无已生效测量。可从下方新增并提交。</p>
        <p v-else-if="!filteredRows.length" class="empty-note">没有匹配的测量 <button class="inline-key" @click="query = ''">清空搜索</button></p>
        <table v-else class="instrument-table" data-testid="active-measurements" aria-label="已生效测量与当前读数">
          <thead><tr><th>标签 / 特征</th><th>来源 / 时间窗</th><th>当前读数</th><th>操作</th></tr></thead>
          <tbody>
            <tr
              v-for="row in filteredRows"
              :key="row.spec.tag"
              :data-testid="`active-measurement-${row.spec.tag}`"
              :data-tag="row.spec.tag"
              :data-channel="row.ratio ? '' : row.spec.channel"
              :data-feature="row.spec.feature"
              :data-color="row.color"
              :data-selected="isActiveSelected(row.spec.tag) ? 'true' : 'false'"
              :class="{ 'is-selected-row': isActiveSelected(row.spec.tag), 'is-ratio-row': row.ratio }"
              :style="{ '--row-color': row.color }"
              :title="`点击选中 ${row.spec.tag}，双击定位`"
              @click="onActiveRowClick(row.spec.tag)"
              @dblclick="onActiveRowDblClick(row.spec.tag, $event)"
            >
              <td>
                <div class="spec-title">
                  <i :style="{ backgroundColor: row.color }"></i>
                  <button class="inline-key mono" :title="displayName(row.spec.tag)">{{ row.spec.tag }}</button>
                  <small v-if="row.version !== null" class="quiet mono" title="定义版本">v{{ row.version }}</small>
                  <button v-if="row.workerIds.length === 1" class="inline-key mono measure-worker"
                    :data-testid="'measurement-worker-' + row.spec.tag" :title="'查看反馈任务 ' + row.workerIds[0]"
                    @click.stop="openSubscription(row.spec.tag, row.workerIds[0])">{{ row.workerIds[0] }} ↗</button>
                  <select v-else-if="row.workerIds.length > 1" class="measure-worker"
                    :data-testid="'measurement-workers-' + row.spec.tag" :aria-label="row.spec.tag + ' 的订阅任务'"
                    @click.stop @change="chooseSubscription(row.spec.tag, $event)">
                    <option value="" disabled selected>{{ row.workerIds.length }} 路</option>
                    <option v-for="id in row.workerIds" :key="id" :value="id">{{ id }}</option>
                  </select>
                </div>
                <small class="quiet">{{ featureDisplay(row.spec.feature) }}
                  <span v-if="isMeanFeature(row.spec.feature) && row.spec.plateau_check" class="plateau-flag"
                    :title="'平台容差 ' + row.spec.plateau_abs_v + ' V + ' + formatNumber(row.spec.plateau_rel * 100, 4) + '% × |均值|'"> · 平台检查</span>
                </small>
              </td>
              <td>
                <span v-if="row.ratio" class="mono">{{ row.spec.numerator_tag || '?' }} / {{ row.spec.denominator_tag || '?' }}</span>
                <template v-else>
                  <span class="mono">{{ channelLabel(row.spec.channel) }}</span>
                  <small v-if="row.spec.semantic" class="quiet"> · {{ row.spec.semantic }}</small>
                  <div class="mono quiet">{{ windowText(row.spec) }}</div>
                </template>
                <div v-if="row.ratio && row.spec.semantic" class="quiet">{{ row.spec.semantic }}</div>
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
                  等待读数
                </span>
              </td>
              <td class="cell-actions">
                <button
                  type="button"
                  class="inline-key"
                  :data-testid="`active-measurement-locate-${row.spec.tag}`"
                  :disabled="row.ratio"
                  :title="row.ratio ? 'Ratio 不使用时间窗，无法定位' : '显式缩放到该窗口及两侧（保留选中）'"
                  @click.stop="locateMeasurement(row.spec.tag)"
                >
                  定位
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <footer class="pane-foot">
        <span v-if="fitted" class="mono" data-testid="reading-meta" :title="readingMeta">{{ readingMeta }}</span>
        <span v-else data-testid="reading-waiting-all">等待匹配当前代次与测量版本的读数</span>
      </footer>
    </article>
    <article class="surface tool-pane measure-draft">
      <header class="instrument-bar grain">
        <h2>测量草稿 · {{ rows.length }}</h2>
        <span :class="'state-' + draftBadge.tone" data-testid="measurement-draft-state">{{ draftBadge.text }}</span>
        <span class="grow"></span>
        <button
          type="button"
          class="key"
          data-testid="measurement-add"
          :disabled="pending || !scope.draftsReady || rows.length >= MAX_MEASUREMENT_ROWS"
          title="新增一条 Mean 草稿（整帧默认窗口：0 – 0 ms，0 表示帧尾）"
          @click="onAdd"
        >
          ＋ 标量
        </button>
        <button
          type="button"
          class="key"
          data-testid="measurement-add-ratio"
          :disabled="pending || !scope.draftsReady || rows.length >= MAX_MEASUREMENT_ROWS"
          title="新增一条 Ratio 草稿（引用本快照内可用的标量测量 tag；不使用通道/时间窗）"
          @click="onAddRatio"
        >
          ＋ Ratio
        </button>
        <button
          type="button"
          class="key"
          data-testid="measurement-load-active"
          :disabled="pending || !scope.state?.measurement?.known || activeRows.length === 0"
          title="把当前已生效测量复制为草稿（仅本地，不发送请求）"
          @click="onLoadActive"
        >
          从生效列表回填
        </button>
        <button
          type="button"
          class="key action-danger"
          style="height: 28px; padding: 0 10px; font-size: 12px;"
          data-testid="measurement-clear"
          :disabled="pending || rows.length === 0"
          title="清空本地草稿列表；需再提交测量才会清空生效测量"
          @click="onClear"
        >
          清空草稿
        </button>
        <span class="divider"></span>
        <button
          type="button"
          class="key"
          data-testid="measurement-window-edit-toggle"
          :aria-pressed="windowUnlocked"
          :disabled="!canUnlock || pending"
          :title="
            !canUnlock
              ? '先点击选中一个草稿中的标量测量行，再解锁编辑窗口'
              : windowUnlocked
                ? '锁定窗口'
                : '解锁：可直接在波形上拖动窗口'
          "
          @click="onToggleWindowEdit"
        >
          {{ windowUnlocked ? '锁定窗口' : '解锁窗口' }}
        </button>
        <button
          type="button"
          class="key action-primary"
          style="height: 30px; padding: 0 14px;"
          data-testid="measurement-submit"
          :disabled="!canSubmit"
          :title="submitDisabledReason || '发送完整 specs 快照（可空数组清空）'"
          @click="onSubmit"
        >
          <span v-if="pending" class="spinner" aria-hidden="true"></span>
          {{ pending ? '正在提交…' : rows.length ? '提交测量' : '提交清空测量' }}
        </button>
      </header>
      <p v-if="!rows.length" class="tool-blank" data-testid="measurement-draft-empty">草稿为空。提交会同时清空生效测量。</p>
      <div v-else ref="draftList" class="scroll-pane draft-table" data-testid="measurement-draft-rows"
        role="region" aria-label="测量草稿编辑列表" tabindex="0">
        <div class="draft-columns">
          <span>#</span><span>标签</span><span title="仅保存在文件中">显示名</span><span>特征</span>
          <span>通道</span><span>起始 ms</span><span>结束 ms</span><span>说明</span>
          <span title="峰峰值超过绝对容差与相对容差×均值绝对值之和时提示">平台检查 · 绝对 V / 相对 %</span><span>操作</span>
        </div>
        <fieldset class="measure-entries" :disabled="pending || !scope.draftsReady">
          <legend class="sr-only">测量草稿行（提交等待期间锁定）</legend>
          <div
            v-for="(row, index) in rows"
            :key="row.key"
            class="draft-row-group spec-line"
            :class="{ 'is-selected-row': isRowSelected(row), 'is-ratio-row': rowIsRatio(row) }"
            :style="{ '--row-color': rowColor(row) }"
            :data-testid="`measurement-row-${index}`"
            :data-tag="row.spec.tag"
            :data-feature="row.spec.feature"
            :data-channel="rowIsRatio(row) ? '' : row.spec.channel"
            :data-color="rowColor(row)"
            :data-selected="isRowSelected(row) ? 'true' : 'false'"
            :data-ratio="rowIsRatio(row) ? 'true' : 'false'"
            role="group"
            :aria-label="`第 ${index + 1} 行测量草稿（${row.spec.tag || '未命名'}，${featureDisplay(row.spec.feature)}）`"
            :aria-current="isRowSelected(row) ? 'true' : undefined"
            @click="onRowClick(row)"
            @dblclick="onRowDblClick(row, $event)"
          >
            <button type="button" class="mrow-index mono" :class="{ 'is-draft': scope.selectionOrigin === 'draft' && isRowSelected(row) }"
              :aria-label="'选择第 ' + (index + 1) + ' 行'" :aria-pressed="isRowSelected(row)" :title="row.spec.tag">{{ index + 1 }}</button>
            <div class="spec-cell">
              <label class="sr-only" :for="`measurement-tag-${index}`">标签 tag <span class="req">*</span></label>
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
                @input="onTagEdited(row)"
              />
            </div>
            <div class="spec-cell">
              <label class="sr-only" :for="`measurement-name-${index}`">显示名 <span class="tiny">仅草稿/配置，不提交运行时</span></label>
              <input
                :id="`measurement-name-${index}`"
                v-model="row.name"
                class="input"
                type="text"
                :data-testid="`measurement-name-${index}`"
                placeholder="可选显示名"
                autocomplete="off"
              />
            </div>
            <div class="spec-cell">
              <label class="sr-only" :for="`measurement-feature-${index}`">特征 feature <span class="req">*</span></label>
              <select
                :id="`measurement-feature-${index}`"
                class="input"
                :value="featureOptionValue(row.spec.feature)"
                :data-testid="`measurement-feature-${index}`"
                @change="onFeatureChange(row, $event)"
              >
                <option v-if="!isKnownFeature(row.spec.feature)" :value="row.spec.feature">
                  未识别：{{ row.spec.feature || '（空）' }}
                </option>
                <option v-for="item in featureOptionsFor(row)" :key="item" :value="item">
                  {{ item }}
                </option>
              </select>
            </div>
            <div v-if="!rowIsRatio(row)" class="spec-cell">
              <label class="sr-only" :for="`measurement-channel-${index}`">通道 <span class="req">*</span></label>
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
            </div>
            <template v-if="!rowIsRatio(row)">
              <div class="spec-cell">
                <label class="sr-only" :for="`measurement-start-${index}`">起始 ms <span class="req">*</span></label>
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
                  @commit="() => onWindowNumericCommit(row)"
                />
              </div>
              <div class="spec-cell">
                <label class="sr-only" :for="`measurement-end-${index}`">结束 ms <span class="req">*</span> <span class="tiny">0 = 帧尾</span></label>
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
                  @commit="() => onWindowNumericCommit(row)"
                />
              </div>
            </template>
            <div v-if="rowIsRatio(row)" class="fraction-input">
              <small>分子</small>
              <div class="spec-cell">
                <label class="sr-only" :for="`measurement-numerator-${index}`">分子 <span class="req">*</span></label>
                <select
                  :id="`measurement-numerator-${index}`"
                  class="input"
                  :value="row.spec.numerator_tag"
                  :data-testid="`measurement-numerator-${index}`"
                  :aria-describedby="rowErrors(row).length ? rowErrorId(row) : undefined"
                  :aria-invalid="rowErrors(row).length ? 'true' : undefined"
                  @change="onRatioRefChange(row, 'numerator_tag', $event)"
                >
                  <option value="">选择标量…</option>
                  <option v-if="ratioCurrentInvalid(row, row.spec.numerator_tag)" :value="row.spec.numerator_tag">
                    不可用/未找到：{{ row.spec.numerator_tag }}
                  </option>
                  <option v-for="choice in scalarTagChoices(row)" :key="`num-${choice.tag}`" :value="choice.tag">{{ choice.label }}</option>
                </select>
              </div>
              <small>分母</small>
              <div class="spec-cell">
                <label class="sr-only" :for="`measurement-denominator-${index}`">分母 <span class="req">*</span></label>
                <select
                  :id="`measurement-denominator-${index}`"
                  class="input"
                  :value="row.spec.denominator_tag"
                  :data-testid="`measurement-denominator-${index}`"
                  :aria-describedby="rowErrors(row).length ? rowErrorId(row) : undefined"
                  :aria-invalid="rowErrors(row).length ? 'true' : undefined"
                  @change="onRatioRefChange(row, 'denominator_tag', $event)"
                >
                  <option value="">选择标量…</option>
                  <option v-if="ratioCurrentInvalid(row, row.spec.denominator_tag)" :value="row.spec.denominator_tag">
                    不可用/未找到：{{ row.spec.denominator_tag }}
                  </option>
                  <option v-for="choice in scalarTagChoices(row)" :key="`den-${choice.tag}`" :value="choice.tag">{{ choice.label }}</option>
                </select>
              </div>
            </div>
            <div class="spec-cell">
              <label class="sr-only" :for="`measurement-semantic-${index}`">说明 semantic</label>
              <input
                :id="`measurement-semantic-${index}`"
                v-model="row.spec.semantic"
                class="input"
                type="text"
                :data-testid="`measurement-semantic-${index}`"
                placeholder="可选说明"
                autocomplete="off"
              />
            </div>
            <div v-if="rowIsMean(row)" class="plateau-fields" data-testid="measurement-plateau-fields">
              <label class="plateau-option" title="当峰峰值超过绝对容差 + 相对容差 × |均值| 时提示，不暂停反馈">
                <input
                  type="checkbox"
                  :checked="row.spec.plateau_check === true"
                  :data-testid="`measurement-plateau-check-${index}`"
                  @change="onPlateauCheck(row, $event)"
                />

                <span class="sr-only">启用平台检查</span>
              </label>
              <div v-show="row.spec.plateau_check" class="tolerances">
                <div class="spec-cell">
                  <label class="sr-only" :for="`measurement-plateau-abs-${index}`">绝对容差 plateau_abs_v <span class="unit">V</span></label>
                  <NumberInput
                    :id="`measurement-plateau-abs-${index}`"
                    :model-value="Number.isFinite(row.spec.plateau_abs_v) ? row.spec.plateau_abs_v : null"
                    :data-testid="`measurement-plateau-abs-${index}`"
                    :min="0"
                    :step="0.001"
                    placeholder="0.01"
                    @update:model-value="(value) => onPlateauAbs(row, value)"
                  />
                </div>
                <div class="spec-cell">
                  <label class="sr-only" :for="`measurement-plateau-rel-${index}`">相对容差 plateau_rel <span class="unit">%</span></label>
                  <NumberInput
                    :id="`measurement-plateau-rel-${index}`"
                    :model-value="plateauRelPercent(row)"
                    :data-testid="`measurement-plateau-rel-${index}`"
                    :min="0"
                    :step="0.1"
                    placeholder="5"
                    @update:model-value="(value) => onPlateauRelPercent(row, value)"
                  />
                </div>
              </div>
              <span v-if="!row.spec.plateau_check" class="quiet">未启用</span>
            </div>
            <span v-else class="quiet">—</span>
            <div class="spec-actions">
              <button
                type="button"
                class="inline-key"
                :data-testid="`measurement-locate-${index}`"
                :disabled="rowIsRatio(row) || !row.spec.tag.trim()"
                :title="rowIsRatio(row) ? 'Ratio 不使用时间窗，无法定位' : '显式缩放到该窗口及两侧（保留选中；不改变定义）'"
                @click.stop="onLocate(row)"
              >
                定位
              </button>
              <button
                type="button"
                class="inline-key danger-link"
                :data-testid="`measurement-delete-${index}`"
                :disabled="pending"
                :aria-label="`删除第 ${index + 1} 行测量草稿${row.spec.tag ? `（${row.spec.tag}）` : ''}`"
                title="从草稿中删除该行（不会立即生效，需再提交测量）"
                @click.stop="onRemove(row)"
              >
                删除
              </button>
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
          </div>
        </fieldset>
      </div>
      <div v-if="!validation.ok || validation.warnings.length || addError" class="validation-notes">
        <p v-if="addError" class="note-inline note-warn" data-testid="measurement-add-note" role="status">{{ addError }}</p>
        <div v-if="!validation.ok" class="error-box" data-testid="measurement-validation" role="alert">
          <strong>请修正测量草稿</strong>
          <ul>
            <li v-for="error in validation.errors" :key="error">{{ error }}</li>
          </ul>
        </div>
        <div v-else-if="validation.warnings.length" class="warn-box" data-testid="measurement-warnings" role="status">
          <strong>请留意</strong>
          <ul>
            <li v-for="warning in validation.warnings" :key="warning">{{ warning }}</li>
          </ul>
        </div>
      </div>
      <div
        v-show="feedback.phase !== 'idle'" class="result-box measure-receipt"
        :class="`result-${feedback.phase}`"
        data-testid="measurement-status"
        :data-phase="feedback.phase"
        role="status"
        aria-live="polite"
      >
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
        <p v-if="feedback.phase === 'unknown'" class="result-note">已重读状态，未自动重试。请核对生效版本。</p>
      </div>
      <footer class="pane-foot">
        <b :class="{ warning: windowUnlocked }" data-testid="measurement-window-edit-state" :data-unlocked="windowUnlocked">
          {{ windowUnlocked ? '已解锁 · ' + selectedTag : '窗口锁定' }}
        </b>
        <span data-testid="measurement-window-hint">
          {{ windowUnlocked ? '拖动松手后提交完整草稿' : '结束填 0 表示帧尾' }}
        </span>
        <span class="grow"></span>
        <span v-if="submitDisabledReason" class="warning" data-testid="measurement-submit-hint">{{ submitDisabledReason }}</span>
      </footer>
    </article>
  </div>
</template>
