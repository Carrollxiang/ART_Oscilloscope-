<script setup lang="ts">
/**
 * 测量历史回放（独立只读入口）。
 * 只调用 /api/history/meta|items|series|summary|export.csv，全部为只读 GET；
 * 不导入实时 store/api/types，不建立 WebSocket，不发送任何写请求，不读取记录器内存或触发提交。
 * 页面只展示服务端返回的已提交数据；最后提交之后的内存数据一律不显示。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import HistoryChart from './HistoryChart.vue';
import {
  MAX_POINTS,
  csvUrl,
  errorText,
  fetchCsv,
  fetchItems,
  fetchMeta,
  fetchSeries,
  fetchSummary,
  isAbortError,
} from './api';
import type {
  FeedbackInterval,
  HistoryDefinition,
  HistoryItem,
  HistoryMeta,
  HistoryPoint,
  SeriesItem,
  SeriesResponse,
  SummaryResponse,
  TimeSelection,
  ZoomRequest,
} from './types';
import {
  activeDefinition,
  definitionsOverlapping,
  deviceAt,
  feedbackForTagAt,
  gapKindCounts,
  isFaultEvent,
  pointAt,
  pointIssueNotes,
  sortDeviceEvents,
  workerOrder,
} from './data';
import {
  GAP_KIND_ORDER,
  deviceStateInfo,
  deviceToneClass,
  displayTimezone,
  featureLabel,
  feedbackStatusInfo,
  fmtDateTime,
  fmtDuration,
  fmtShort,
  fmtTime,
  fmtUtc,
  formatCount,
  formatNumber,
  formatValue,
  gapKindDescription,
  gapKindLabel,
  gapKindTone,
  isoUtc,
  localInputToMs,
  msToLocalInput,
  parseTime,
  qualityNotes,
} from './format';

const PRESETS = [
  { key: '1h', label: '1 小时', ms: 3600e3 },
  { key: '6h', label: '6 小时', ms: 6 * 3600e3 },
  { key: '24h', label: '24 小时', ms: 24 * 3600e3 },
  { key: '3d', label: '3 天', ms: 3 * 86400e3 },
  { key: '7d', label: '7 天', ms: 7 * 86400e3 },
  { key: '30d', label: '30 天', ms: 30 * 86400e3 },
] as const;
const DEFAULT_PRESET = '24h';
const MIN_VIEW_MS = 5000;
const MAX_SELECTED = 64;
const AUTO_SELECT_COUNT = 3;
const SERIES_DEBOUNCE_MS = 140;

// ---- 元数据 ----
const meta = ref<HistoryMeta | null>(null);
const metaLoading = ref(false);
const metaError = ref('');
const refreshing = ref(false);
const dark = ref(false);

// ---- 查询范围与视野 ----
const rangePreset = ref<string>(DEFAULT_PRESET);
const rangeAnchor = ref(true);
const baseFrom = ref(0);
const baseTo = ref(0);
const viewFrom = ref(0);
const viewTo = ref(0);
const customFrom = ref('');
const customTo = ref('');
const rangeError = ref('');

// ---- 测量项 ----
const items = ref<HistoryItem[]>([]);
const itemsLoading = ref(false);
const itemsError = ref('');
const selectedTags = ref<string[]>([]);
const itemFilter = ref('');
const itemHint = ref('');

// ---- 曲线数据 ----
const series = ref<SeriesResponse | null>(null);
const seriesLoading = ref(false);
const seriesError = ref('');

// ---- 游标 / 选区 / 统计 ----
const hoverTime = ref<number | null>(null);
const pinnedTime = ref<number | null>(null);
const selection = ref<TimeSelection | null>(null);
const selectionAnchor = ref<number | null>(null);
const selectionError = ref('');
const summary = ref<SummaryResponse | null>(null);
const summaryLoading = ref(false);
const summaryError = ref('');

// ---- CSV ----
const csvBusy = ref(false);
const csvError = ref('');

// 请求序列与取消控制器：避免旧响应覆盖新选择。
let itemsSeq = 0;
let seriesSeq = 0;
let summarySeq = 0;
let itemsAbort: AbortController | null = null;
let seriesAbort: AbortController | null = null;
let summaryAbort: AbortController | null = null;
let csvAbort: AbortController | null = null;
let seriesTimer: ReturnType<typeof setTimeout> | null = null;

// ---- 计算值 ----
const latestCommittedMs = computed(() => parseTime(meta.value?.latest_committed_utc));
const anchorMs = computed(
  () => latestCommittedMs.value ?? parseTime(meta.value?.server_time_utc) ?? Date.now(),
);
const timezoneLabel = computed(() => displayTimezone(anchorMs.value));
const emptyHistory = computed(() => meta.value !== null && latestCommittedMs.value === null);
const monthsLabel = computed(() => {
  const months = meta.value?.months ?? [];
  return months.length ? months.map((month) => month.month).join('、') : '无';
});
const busy = computed(() => metaLoading.value || refreshing.value);

const cursorTime = computed(() => pinnedTime.value ?? hoverTime.value);
const isPinned = computed(() => pinnedTime.value !== null);
const viewZoomed = computed(
  () => viewFrom.value > baseFrom.value + 0.5 || viewTo.value < baseTo.value - 0.5,
);
const rangeLabel = computed(
  () =>
    `${fmtDateTime(baseFrom.value)} → ${fmtDateTime(baseTo.value)}（${fmtDuration(baseTo.value - baseFrom.value)}）`,
);

const selectedSet = computed(() => new Set(selectedTags.value));
const selectedItems = computed<HistoryItem[]>(() =>
  selectedTags.value
    .map((tag) => items.value.find((item) => item.tag === tag))
    .filter((item): item is HistoryItem => Boolean(item)),
);
const seriesByTag = computed(() => {
  const map = new Map<string, SeriesItem>();
  for (const item of series.value?.items ?? []) map.set(item.tag, item);
  return map;
});
const chartEntries = computed(() => {
  const out: { item: HistoryItem; seriesItem: SeriesItem; colorIndex: number }[] = [];
  for (const item of selectedItems.value) {
    const seriesItem = seriesByTag.value.get(item.tag);
    if (seriesItem) out.push({ item, seriesItem, colorIndex: selectedTags.value.indexOf(item.tag) });
  }
  return out;
});
const loadingPlaceholders = computed(() =>
  selectedItems.value.filter((item) => !seriesByTag.value.has(item.tag)),
);
const missingSeriesTags = computed(() =>
  selectedTags.value.filter((tag) => !seriesByTag.value.has(tag)),
);
const hasMerged = (item: HistoryItem): boolean => {
  const seriesItem = seriesByTag.value.get(item.tag);
  return Boolean(seriesItem && seriesItem.points.some((point) => (point.merged_count ?? 1) > 1));
};

const visibleItems = computed(() => {
  const keyword = itemFilter.value.trim().toLowerCase();
  if (!keyword) return items.value;
  return items.value.filter((item) =>
    [item.tag, item.name, item.feature, item.unit]
      .map((value) => String(value ?? '').toLowerCase())
      .some((value) => value.includes(keyword)),
  );
});

const feedbackAll = computed<FeedbackInterval[]>(() => series.value?.feedback ?? []);
const deviceEvents = computed(() => series.value?.device_events ?? []);
const workerOrderList = computed(() => workerOrder(feedbackAll.value));
const gapCounts = computed(() => gapKindCounts(series.value?.items ?? []));

function overlapsView(entry: FeedbackInterval, from: number, to: number): boolean {
  const start = parseTime(entry.valid_from_utc);
  if (start === null) return false;
  const end = parseTime(entry.valid_to_utc);
  return start < to && (end === null || end > from);
}

const viewFeedback = computed(() => {
  const from = viewFrom.value;
  const to = viewTo.value;
  return [...feedbackAll.value]
    .filter((entry) => overlapsView(entry, from, to))
    .sort(
      (a, b) =>
        a.worker_id.localeCompare(b.worker_id) ||
        (parseTime(a.valid_from_utc) ?? 0) - (parseTime(b.valid_from_utc) ?? 0),
    );
});

const viewDeviceEvents = computed(() =>
  sortDeviceEvents(deviceEvents.value).filter((event) => {
    const at = parseTime(event.effective_from_utc);
    return at !== null && at >= viewFrom.value && at <= viewTo.value;
  }),
);

interface CursorRow {
  tag: string;
  name: string;
  unit: string;
  colorIndex: number;
  point: HistoryPoint | null;
  definition: HistoryDefinition | null;
  feedback: FeedbackInterval[];
}

const cursorRows = computed<CursorRow[]>(() => {
  const at = cursorTime.value;
  if (at === null) return [];
  return selectedItems.value.map((item) => {
    const seriesItem = seriesByTag.value.get(item.tag);
    return {
      tag: item.tag,
      name: item.name,
      unit: item.unit,
      colorIndex: selectedTags.value.indexOf(item.tag),
      point: seriesItem ? pointAt(seriesItem.points, at) : null,
      definition: activeDefinition(seriesItem?.definitions ?? [], at),
      feedback: feedbackForTagAt(feedbackAll.value, item.tag, at),
    };
  });
});

const cursorDevice = computed(() =>
  cursorTime.value !== null ? deviceAt(deviceEvents.value, cursorTime.value) : null,
);
const cursorAfterCommit = computed(
  () =>
    cursorTime.value !== null &&
    latestCommittedMs.value !== null &&
    cursorTime.value > latestCommittedMs.value,
);

const definitionViews = computed(() => {
  const at = cursorTime.value;
  return selectedItems.value.map((item) => {
    const seriesItem = seriesByTag.value.get(item.tag);
    const defs = seriesItem?.definitions ?? [];
    return {
      tag: item.tag,
      name: item.name,
      colorIndex: selectedTags.value.indexOf(item.tag),
      active: at !== null ? activeDefinition(defs, at) : null,
      versions: definitionsOverlapping(defs, viewFrom.value, viewTo.value),
    };
  });
});

const summaryByTag = computed(() => {
  const map = new Map<string, SummaryResponse['items'][number]>();
  for (const row of summary.value?.items ?? []) map.set(row.tag, row);
  return map;
});
const summaryRows = computed(() =>
  selectedItems.value.map((item) => ({ item, row: summaryByTag.value.get(item.tag) ?? null })),
);
const selectionDefs = computed(() => {
  const active = selection.value;
  if (!active) return [];
  return selectedItems.value.map((item) => {
    const seriesItem = seriesByTag.value.get(item.tag);
    return {
      item,
      defs: definitionsOverlapping(seriesItem?.definitions ?? [], active.from, active.to),
    };
  });
});

const csvRange = computed<TimeSelection>(() =>
  selection.value ?? { from: baseFrom.value, to: baseTo.value },
);
const csvHref = computed(() => {
  const tags = selectedTags.value;
  const range = csvRange.value;
  if (!tags.length || !(range.to > range.from) || range.from <= 0) return '';
  return csvUrl(isoUtc(range.from), isoUtc(range.to), tags);
});
const csvFilename = computed(() => {
  const range = csvRange.value;
  const compact = (ms: number): string => new Date(ms).toISOString().slice(0, 16).replace(/[-:T]/g, '');
  return `history_${compact(range.from)}_${compact(range.to)}.csv`;
});

// ---- 展示辅助 ----
function clamp(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

function itemName(tag: string): string {
  if (!tag) return '—';
  const found =
    items.value.find((item) => item.tag === tag) ??
    series.value?.items.find((item) => item.tag === tag);
  return found ? `${found.name}（${found.tag}）` : tag;
}

function unitOf(tag: string): string {
  return (
    items.value.find((item) => item.tag === tag)?.unit ??
    series.value?.items.find((item) => item.tag === tag)?.unit ??
    ''
  );
}

function sourceName(tag: string): string {
  if (!tag) return '—';
  const found =
    series.value?.items.find((item) => item.tag === tag) ??
    items.value.find((item) => item.tag === tag);
  return found ? `${found.name}（${found.tag}）` : tag;
}

function workerColor(workerId: string): string {
  const index = Math.max(0, workerOrderList.value.indexOf(workerId));
  return `var(--h-target-${index % 6})`;
}

function tagColor(tag: string): string {
  const index = selectedTags.value.indexOf(tag);
  return index >= 0 ? `var(--h-tag-${index % 8})` : 'var(--h-muted)';
}

function combinedIssueNotes(point: HistoryPoint): string {
  return [...pointIssueNotes(point), ...qualityNotes(point.quality)].join('；');
}

// ---- 元数据读取 ----
async function init(): Promise<void> {
  if (metaLoading.value) return;
  metaLoading.value = true;
  metaError.value = '';
  try {
    const next = await fetchMeta();
    meta.value = next;
    if (next.latest_committed_utc) {
      const anchor = parseTime(next.latest_committed_utc) ?? anchorMs.value;
      resetForRange(anchor - 24 * 3600e3, anchor, DEFAULT_PRESET, true);
    }
  } catch (error) {
    metaError.value = errorText(error);
  } finally {
    metaLoading.value = false;
  }
}

async function refreshAll(): Promise<void> {
  if (busy.value) return;
  refreshing.value = true;
  metaError.value = '';
  try {
    const next = await fetchMeta();
    meta.value = next;
    if (!next.latest_committed_utc) {
      // 历史库变为空：清除旧视图，避免把上次读取结果当作当前状态。
      items.value = [];
      selectedTags.value = [];
      series.value = null;
      seriesError.value = '';
      itemsError.value = '';
      pinnedTime.value = null;
      hoverTime.value = null;
      clearSelection();
      return;
    }
    if (rangeAnchor.value) {
      const preset =
        PRESETS.find((entry) => entry.key === rangePreset.value) ??
        PRESETS.find((entry) => entry.key === DEFAULT_PRESET)!;
      const anchor = parseTime(next.latest_committed_utc) ?? anchorMs.value;
      resetForRange(anchor - preset.ms, anchor, preset.key, true);
    } else {
      // 自定义范围：保持范围、视野、游标与选区，只重新读取已提交数据。
      const ok = await loadItems();
      if (ok) {
        await loadSeries();
        if (selection.value) void loadSummary();
      }
    }
  } catch (error) {
    metaError.value = errorText(error);
  } finally {
    refreshing.value = false;
  }
}

// ---- 范围与测量项 ----
function resetForRange(
  fromMs: number,
  toMs: number,
  preset: string,
  anchored: boolean,
): void {
  rangePreset.value = preset;
  rangeAnchor.value = anchored;
  baseFrom.value = fromMs;
  baseTo.value = toMs;
  viewFrom.value = fromMs;
  viewTo.value = toMs;
  customFrom.value = msToLocalInput(fromMs);
  customTo.value = msToLocalInput(toMs);
  rangeError.value = '';
  itemHint.value = '';
  itemFilter.value = '';
  pinnedTime.value = null;
  hoverTime.value = null;
  clearSelection();
  items.value = [];
  selectedTags.value = [];
  itemsError.value = '';
  itemsLoading.value = false;
  series.value = null;
  seriesError.value = '';
  seriesLoading.value = false;
  void loadInitialForRange();
}

async function loadInitialForRange(): Promise<void> {
  const ok = await loadItems();
  if (!ok) return;
  await loadSeries();
  if (selection.value) void loadSummary();
}

function applyQuick(key: string): void {
  const preset = PRESETS.find((entry) => entry.key === key);
  if (!preset) return;
  const anchor = anchorMs.value;
  resetForRange(anchor - preset.ms, anchor, preset.key, true);
}

function applyCustom(): void {
  const from = localInputToMs(customFrom.value);
  const to = localInputToMs(customTo.value);
  if (from === null || to === null) {
    rangeError.value = '请输入完整的起始与结束时间（本地时间，精确到秒）。';
    return;
  }
  if (from >= to) {
    rangeError.value = '起始时间必须早于结束时间。';
    return;
  }
  resetForRange(from, to, 'custom', false);
}

async function loadItems(): Promise<boolean> {
  itemsSeq += 1;
  const seq = itemsSeq;
  itemsAbort?.abort();
  const controller = new AbortController();
  itemsAbort = controller;
  itemsLoading.value = true;
  itemsError.value = '';
  const from = isoUtc(baseFrom.value);
  const to = isoUtc(baseTo.value);
  try {
    const response = await fetchItems(from, to, controller.signal);
    if (seq !== itemsSeq) return false;
    items.value = response.items;
    const available = new Set(response.items.map((item) => item.tag));
    let next = selectedTags.value.filter((tag) => available.has(tag));
    if (!next.length) next = response.items.slice(0, AUTO_SELECT_COUNT).map((item) => item.tag);
    selectedTags.value = next.slice(0, MAX_SELECTED);
    return true;
  } catch (error) {
    if (isAbortError(error) || seq !== itemsSeq) return false;
    items.value = [];
    selectedTags.value = [];
    series.value = null;
    clearSelection();
    itemsError.value = errorText(error);
    return false;
  } finally {
    if (seq === itemsSeq) {
      itemsLoading.value = false;
      itemsAbort = null;
    }
  }
}

function reloadCurrentRange(): void {
  void loadInitialForRange();
}

function toggleTag(tag: string): void {
  const index = selectedTags.value.indexOf(tag);
  if (index >= 0) {
    selectedTags.value = selectedTags.value.filter((value) => value !== tag);
    itemHint.value = '';
  } else if (selectedTags.value.length >= MAX_SELECTED) {
    itemHint.value = `最多同时选择 ${MAX_SELECTED} 路测量（接口 tags 上限）。请先取消部分测量项。`;
    return;
  } else {
    selectedTags.value = [...selectedTags.value, tag];
    itemHint.value = '';
  }
  afterTagsChanged();
}

function selectVisibleItems(): void {
  const merged = [...selectedTags.value];
  for (const item of visibleItems.value) {
    if (merged.length >= MAX_SELECTED) break;
    if (!merged.includes(item.tag)) merged.push(item.tag);
  }
  selectedTags.value = merged;
  itemHint.value = '';
  afterTagsChanged();
}

function clearSelectedItems(): void {
  selectedTags.value = [];
  itemHint.value = '';
  clearSelection();
  pinnedTime.value = null;
  hoverTime.value = null;
  void loadSeries();
}

function afterTagsChanged(): void {
  if (!selectedTags.value.length) {
    clearSelection();
    pinnedTime.value = null;
    hoverTime.value = null;
  }
  if (pinnedTime.value !== null && (pinnedTime.value < viewFrom.value || pinnedTime.value > viewTo.value)) {
    pinnedTime.value = null;
  }
  void loadSeries();
  if (selection.value) void loadSummary();
}

// ---- 曲线读取（视图变化后防抖，并用序列号丢弃过期响应） ----
async function loadSeries(): Promise<void> {
  if (seriesTimer !== null) {
    clearTimeout(seriesTimer);
    seriesTimer = null;
  }
  seriesSeq += 1;
  const seq = seriesSeq;
  seriesAbort?.abort();
  seriesAbort = null;
  const tags = selectedTags.value.slice();
  if (!tags.length) {
    series.value = null;
    seriesLoading.value = false;
    seriesError.value = '';
    return;
  }
  const controller = new AbortController();
  seriesAbort = controller;
  const from = isoUtc(viewFrom.value);
  const to = isoUtc(viewTo.value);
  seriesLoading.value = true;
  seriesError.value = '';
  try {
    const response = await fetchSeries(from, to, tags, MAX_POINTS, controller.signal);
    if (seq !== seriesSeq) return;
    series.value = response;
  } catch (error) {
    if (isAbortError(error) || seq !== seriesSeq) return;
    series.value = null;
    seriesError.value = errorText(error);
  } finally {
    if (seq === seriesSeq) {
      seriesLoading.value = false;
      seriesAbort = null;
    }
  }
}

function scheduleSeries(): void {
  if (seriesTimer !== null) clearTimeout(seriesTimer);
  seriesTimer = setTimeout(() => {
    seriesTimer = null;
    void loadSeries();
  }, SERIES_DEBOUNCE_MS);
}

// ---- 共享视野 ----
function setView(from: number, to: number): void {
  let nextFrom = clamp(from, baseFrom.value, baseTo.value);
  let nextTo = clamp(to, baseFrom.value, baseTo.value);
  if (nextTo - nextFrom < 1) return;
  if (nextTo - nextFrom > baseTo.value - baseFrom.value) {
    nextFrom = baseFrom.value;
    nextTo = baseTo.value;
  }
  if (nextFrom === viewFrom.value && nextTo === viewTo.value) return;
  viewFrom.value = nextFrom;
  viewTo.value = nextTo;
  if (pinnedTime.value !== null && (pinnedTime.value < nextFrom || pinnedTime.value > nextTo)) {
    pinnedTime.value = null;
  }
  if (hoverTime.value !== null && (hoverTime.value < nextFrom || hoverTime.value > nextTo)) {
    hoverTime.value = null;
  }
  if (selection.value && (selection.value.from < nextFrom || selection.value.to > nextTo)) {
    clearSelection();
  }
  if (selectionAnchor.value !== null && (selectionAnchor.value < nextFrom || selectionAnchor.value > nextTo)) {
    selectionAnchor.value = null;
    selectionError.value = '';
  }
  scheduleSeries();
}

function applyZoom(request: ZoomRequest): void {
  const { factor, anchor } = request;
  const span = viewTo.value - viewFrom.value;
  const baseSpan = baseTo.value - baseFrom.value;
  if (!(span > 0) || !(baseSpan > 0) || !Number.isFinite(factor) || factor <= 0) return;
  const newSpan = Math.max(MIN_VIEW_MS, Math.min(baseSpan, span * factor));
  if (newSpan >= baseSpan - 0.5) {
    resetView();
    return;
  }
  if (Math.abs(newSpan - span) < 0.5) return;
  const ratio = clamp((anchor - viewFrom.value) / span, 0, 1);
  let from = anchor - ratio * newSpan;
  let to = from + newSpan;
  if (from < baseFrom.value) {
    from = baseFrom.value;
    to = from + newSpan;
  }
  if (to > baseTo.value) {
    to = baseTo.value;
    from = to - newSpan;
  }
  setView(Math.round(from), Math.round(to));
}

function zoomIn(): void {
  applyZoom({ factor: 0.6, anchor: cursorTime.value ?? (viewFrom.value + viewTo.value) / 2 });
}

function zoomOut(): void {
  applyZoom({ factor: 1 / 0.6, anchor: cursorTime.value ?? (viewFrom.value + viewTo.value) / 2 });
}

function panBy(delta: number): void {
  if (!Number.isFinite(delta) || delta === 0) return;
  const span = viewTo.value - viewFrom.value;
  let from = viewFrom.value + delta;
  let to = from + span;
  if (from < baseFrom.value) {
    from = baseFrom.value;
    to = from + span;
  }
  if (to > baseTo.value) {
    to = baseTo.value;
    from = to - span;
  }
  setView(Math.round(from), Math.round(to));
}

function panLeft(): void {
  panBy(-(viewTo.value - viewFrom.value) * 0.25);
}

function panRight(): void {
  panBy((viewTo.value - viewFrom.value) * 0.25);
}

function resetView(): void {
  setView(baseFrom.value, baseTo.value);
}

// ---- 游标 ----
function setHover(at: number | null): void {
  if (pinnedTime.value !== null) return;
  hoverTime.value = at;
}

function pinCursor(at: number): void {
  pinnedTime.value = clamp(at, viewFrom.value, viewTo.value);
  hoverTime.value = null;
}

function unpinCursor(): void {
  pinnedTime.value = null;
  hoverTime.value = null;
}

function pinAt(at: number | null): void {
  if (at === null || at < viewFrom.value || at > viewTo.value) return;
  pinnedTime.value = at;
  hoverTime.value = null;
}

function stepCursor(direction: -1 | 1): void {
  const span = viewTo.value - viewFrom.value;
  if (!(span > 0)) return;
  const current = pinnedTime.value ?? (viewFrom.value + viewTo.value) / 2;
  const boundaries = new Set<number>();
  for (const item of series.value?.items ?? []) {
    for (const point of item.points) {
      const start = parseTime(point.start_utc);
      const end = parseTime(point.end_utc);
      if (start !== null && end !== null && end > viewFrom.value && start < viewTo.value) {
        boundaries.add(start);
        boundaries.add(end);
      }
    }
  }
  const sorted = [...boundaries].sort((a, b) => a - b);
  let next: number | null = null;
  if (direction > 0) {
    next = sorted.find((value) => value > current + 0.5) ?? null;
  } else {
    for (let index = sorted.length - 1; index >= 0; index -= 1) {
      if (sorted[index] < current - 0.5) {
        next = sorted[index];
        break;
      }
    }
  }
  if (next === null || next < viewFrom.value || next > viewTo.value) {
    next = current + direction * (span / 40);
  }
  pinnedTime.value = clamp(next, viewFrom.value, viewTo.value);
  hoverTime.value = null;
}

function jumpToEdge(start: boolean): void {
  const span = viewTo.value - viewFrom.value;
  const probe = Math.min(1000, span / 100);
  pinnedTime.value = start ? viewFrom.value : Math.max(viewFrom.value, viewTo.value - probe);
  hoverTime.value = null;
}

// ---- 选区与统计 ----
function clearSelection(): void {
  summarySeq += 1;
  summaryAbort?.abort();
  summaryAbort = null;
  selection.value = null;
  selectionAnchor.value = null;
  selectionError.value = '';
  summary.value = null;
  summaryLoading.value = false;
  summaryError.value = '';
}

function makeSelection(range: TimeSelection): void {
  const from = Math.max(baseFrom.value, Math.min(range.from, range.to));
  const to = Math.min(baseTo.value, Math.max(range.from, range.to));
  if (to - from < 1000) {
    selectionError.value = '选区过短（至少 1 秒）。';
    return;
  }
  selectionAnchor.value = null;
  selectionError.value = '';
  selection.value = { from, to };
  void loadSummary();
}

function setSelectionStart(): void {
  const at = cursorTime.value;
  if (at === null) return;
  clearSelection();
  selectionAnchor.value = at;
  selectionError.value = '';
}

function setSelectionEnd(): void {
  const anchor = selectionAnchor.value;
  const at = cursorTime.value;
  if (anchor === null || at === null) return;
  const from = Math.max(baseFrom.value, Math.min(anchor, at));
  const to = Math.min(baseTo.value, Math.max(anchor, at));
  if (to - from < 1000) {
    selectionError.value = '选区起点与终点过近（至少 1 秒），请用 ←/→ 移动游标到更远时刻后重试。';
    return;
  }
  selectionAnchor.value = null;
  selectionError.value = '';
  selection.value = { from, to };
  void loadSummary();
}

async function loadSummary(): Promise<void> {
  summarySeq += 1;
  const seq = summarySeq;
  summaryAbort?.abort();
  summaryAbort = null;
  const active = selection.value;
  const tags = selectedTags.value.slice();
  if (!active || !tags.length) {
    summary.value = null;
    summaryLoading.value = false;
    summaryError.value = '';
    return;
  }
  const controller = new AbortController();
  summaryAbort = controller;
  summaryLoading.value = true;
  summaryError.value = '';
  try {
    const response = await fetchSummary(
      isoUtc(active.from),
      isoUtc(active.to),
      tags,
      controller.signal,
    );
    if (seq !== summarySeq) return;
    summary.value = response;
  } catch (error) {
    if (isAbortError(error) || seq !== summarySeq) return;
    summary.value = null;
    summaryError.value = errorText(error);
  } finally {
    if (seq === summarySeq) {
      summaryLoading.value = false;
      summaryAbort = null;
    }
  }
}

// ---- CSV 下载（优先 fetch + blob 以便显示 413 等错误；链接 href 仍可直接使用） ----
async function downloadCsv(): Promise<void> {
  const url = csvHref.value;
  if (!url || csvBusy.value) return;
  csvBusy.value = true;
  csvError.value = '';
  csvAbort?.abort();
  const controller = new AbortController();
  csvAbort = controller;
  try {
    const { blob, filename } = await fetchCsv(url, controller.signal);
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = filename || csvFilename.value;
    link.rel = 'noopener';
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 2000);
  } catch (error) {
    if (!isAbortError(error)) csvError.value = `CSV 导出失败：${errorText(error)}`;
  } finally {
    if (csvAbort === controller) {
      csvBusy.value = false;
      csvAbort = null;
    }
  }
}

// ---- 键盘（图表聚焦时；输入框内不拦截） ----
function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

function onKeyDown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  if (isEditableTarget(event.target)) return;
  if (!meta.value || emptyHistory.value || !items.value.length) return;
  switch (event.key) {
    case 'ArrowLeft':
      event.preventDefault();
      if (event.shiftKey) panLeft();
      else stepCursor(-1);
      break;
    case 'ArrowRight':
      event.preventDefault();
      if (event.shiftKey) panRight();
      else stepCursor(1);
      break;
    case '+':
    case '=':
      event.preventDefault();
      zoomIn();
      break;
    case '-':
    case '_':
      event.preventDefault();
      zoomOut();
      break;
    case '0':
      event.preventDefault();
      resetView();
      break;
    case 'Home':
      event.preventDefault();
      jumpToEdge(true);
      break;
    case 'End':
      event.preventDefault();
      jumpToEdge(false);
      break;
    case 'Escape':
      if (selection.value || selectionAnchor.value !== null) {
        event.preventDefault();
        clearSelection();
      } else if (pinnedTime.value !== null) {
        event.preventDefault();
        unpinCursor();
      }
      break;
    default:
      break;
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeyDown);
  void init();
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeyDown);
  if (seriesTimer !== null) clearTimeout(seriesTimer);
  itemsAbort?.abort();
  seriesAbort?.abort();
  summaryAbort?.abort();
  csvAbort?.abort();
});
</script>

<template>
  <a class="h-skip" href="#history-main">跳到主要内容</a>
  <div class="history-app" :class="{ graphite: dark }">
    <header class="h-topbar">
      <div class="h-brand">
        <svg viewBox="0 0 40 40" aria-hidden="true">
          <rect x="1" y="1" width="38" height="38" rx="9" fill="none" stroke="currentColor" stroke-width="2" />
          <path
            d="M4 22h6l3-9 4 16 4-20 4 15 3-7 3 5h5"
            fill="none"
            stroke="currentColor"
            stroke-width="2.4"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        <div>
          <h1>ART Oscilloscope <span class="h-title-sub">测量历史回放</span></h1>
          <p class="h-brand-sub">长期测量记录 · 独立只读入口</p>
        </div>
      </div>
      <span class="h-readonly-badge" data-testid="history-readonly">只读 · 只显示已提交数据</span>
      <div class="h-top-meta">
        <div class="h-commit" data-testid="history-last-commit">
          <span class="h-meta-label">最后提交</span>
          <strong data-testid="history-last-commit-value">{{
            latestCommittedMs !== null ? fmtDateTime(latestCommittedMs) : '—'
          }}</strong>
          <span class="h-meta-sub" :title="fmtUtc(latestCommittedMs)">{{
            latestCommittedMs !== null ? fmtUtc(latestCommittedMs) : '尚无已提交数据'
          }}</span>
        </div>
        <div class="h-tz" data-testid="history-timezone">
          <span class="h-meta-label">显示时区</span>
          <strong>{{ timezoneLabel }}</strong>
          <span class="h-meta-sub">接口时间均为 UTC；服务端记录时区 {{ meta?.timezone ?? 'UTC' }}</span>
        </div>
        <button
          type="button"
          class="h-btn h-btn-primary"
          data-testid="history-refresh"
          :disabled="busy"
          :aria-busy="busy"
          @click="refreshAll"
        >
          {{ busy ? '刷新中…' : '刷新' }}
        </button>
        <button
          type="button"
          class="h-btn h-btn-quiet"
          data-testid="history-theme"
          :aria-pressed="dark"
          :title="dark ? '切换到陶白主题' : '切换到石墨主题'"
          @click="dark = !dark"
        >
          {{ dark ? '陶白' : '石墨' }}
        </button>
      </div>
    </header>

    <p class="h-readonly-note" data-testid="history-readonly-note">
      <strong>只读回放：</strong>本页只读取已提交到本地历史库的数据，<strong>不访问实时示波器、设备或反馈，也不会触发提交</strong>。最后提交之后仍在内存中的测量尚不可见；无需开启实时示波器即可使用。刷新只重新读取新的提交，不请求强制 flush。
    </p>

    <main id="history-main" class="h-main">
      <section
        v-if="metaLoading && !meta"
        class="h-state surface"
        data-testid="history-loading"
        role="status"
      >
        <span class="h-spinner" aria-hidden="true"></span>
        <div>
          <h2>正在读取历史元数据…</h2>
          <p class="h-hint">只读访问 /api/history/meta；不会连接实时服务或写入历史库。</p>
        </div>
      </section>

      <section
        v-else-if="metaError && !meta"
        class="h-state h-state-error surface"
        data-testid="history-meta-error"
        role="alert"
      >
        <h2>无法读取历史元数据</h2>
        <p>{{ metaError }}</p>
        <p class="h-hint">请确认只读历史查看器（scope.history_viewer）已启动、地址与端口正确，然后重试。本页不会访问实时接口，也不会发送写请求。</p>
        <button type="button" class="h-btn h-btn-primary" data-testid="history-retry" @click="init">
          重试读取
        </button>
      </section>

      <template v-else-if="meta">
        <div v-if="metaError" class="h-alert h-alert-danger" role="alert" data-testid="history-refresh-error">
          <span><strong>刷新失败：</strong>{{ metaError }}（下方仍为上次成功读取的内容）</span>
          <button type="button" class="h-btn h-btn-small" data-testid="history-refresh-retry" :disabled="busy" @click="refreshAll">
            重试刷新
          </button>
        </div>

        <section
          v-if="emptyHistory"
          class="h-state h-state-empty surface"
          data-testid="history-empty"
        >
          <h2>尚无已提交的历史数据</h2>
          <p>
            当前历史目录中还没有成功提交的记录，因此这里没有可回放的测量。可能原因：历史记录未开启、刚启动尚未到首次提交，或服务运行在模拟模式（模拟模式不记录历史，也不创建或更新历史库）。
          </p>
          <p class="h-hint">
            本页不会请求强制提交，也不会读取记录器内存或实时状态。稍后点击“刷新”重新读取新的提交即可。
          </p>
          <p class="h-empty-meta">
            历史目录：<code>{{ meta.directory || '—' }}</code> · 历史库月份：{{ monthsLabel }} · 最近提交：—
          </p>
          <button
            type="button"
            class="h-btn h-btn-primary"
            data-testid="history-empty-refresh"
            :disabled="refreshing"
            @click="refreshAll"
          >
            {{ refreshing ? '刷新中…' : '刷新' }}
          </button>
        </section>

        <template v-else>
          <section class="h-query surface" aria-labelledby="h-query-title" data-testid="history-query">
            <div class="h-query-top">
              <h2 id="h-query-title">查询范围</h2>
              <div class="h-segments" role="group" aria-label="快捷时间范围（终点为最后提交时间）">
                <button
                  v-for="preset in PRESETS"
                  :key="preset.key"
                  type="button"
                  :data-testid="'history-preset-' + preset.key"
                  :aria-pressed="rangePreset === preset.key"
                  :class="{ 'is-active': rangePreset === preset.key }"
                  @click="applyQuick(preset.key)"
                >
                  {{ preset.label }}
                </button>
              </div>
              <div class="h-custom" role="group" aria-label="自定义时间范围（本地时间）">
                <label class="h-field">
                  <span>从</span>
                  <input v-model="customFrom" type="datetime-local" step="1" data-testid="history-from" />
                </label>
                <label class="h-field">
                  <span>到</span>
                  <input v-model="customTo" type="datetime-local" step="1" data-testid="history-to" />
                </label>
                <button type="button" class="h-btn" data-testid="history-apply-range" @click="applyCustom">
                  应用范围
                </button>
              </div>
            </div>
            <p v-if="rangeError" class="h-error-text" role="alert" data-testid="history-range-error">
              {{ rangeError }}
            </p>
            <div class="h-query-meta">
              <span data-testid="history-range-label">当前查询范围：<strong>{{ rangeLabel }}</strong></span>
              <span>快捷范围以最后提交时间为终点；自定义范围按上方本地时间输入。</span>
              <span>历史库月份：{{ monthsLabel }}（跨月自动查询）</span>
              <span>每路最多显示 {{ MAX_POINTS }} 点；长范围由服务端按有效样本数加权合并。</span>
            </div>

            <div class="h-items-head">
              <h2>
                测量项
                <span class="h-count" data-testid="history-selection-count">已选 {{ selectedTags.length }} / 可选 {{ items.length }}</span>
              </h2>
              <label class="h-search">
                <span>筛选</span>
                <input
                  v-model="itemFilter"
                  type="search"
                  data-testid="history-item-search"
                  placeholder="名称 / 标签 / 特征"
                  autocomplete="off"
                />
              </label>
              <button
                type="button"
                class="h-btn h-btn-small"
                data-testid="history-select-all"
                :disabled="!visibleItems.length || selectedTags.length >= MAX_SELECTED"
                @click="selectVisibleItems"
              >
                全选{{ itemFilter.trim() ? '筛选结果' : '' }}
              </button>
              <button
                type="button"
                class="h-btn h-btn-small"
                data-testid="history-clear-tags"
                :disabled="!selectedTags.length"
                @click="clearSelectedItems"
              >
                清空选择
              </button>
              <span class="h-hint">来自接口 items；可多选（最多 {{ MAX_SELECTED }} 路）</span>
            </div>
            <p v-if="itemHint" class="h-hint h-warn-text" data-testid="history-item-hint">{{ itemHint }}</p>

            <div v-if="itemsLoading" class="h-inline-loading" data-testid="history-items-loading" role="status">
              <span class="h-spinner" aria-hidden="true"></span>正在读取该范围内的测量项…
            </div>
            <div v-else-if="itemsError" class="h-alert h-alert-danger" role="alert" data-testid="history-items-error">
              <span>读取测量项失败：{{ itemsError }}</span>
              <button type="button" class="h-btn h-btn-small" data-testid="history-items-retry" @click="reloadCurrentRange">
                重试
              </button>
            </div>
            <p v-else-if="!items.length" class="h-empty-inline" data-testid="history-range-empty">
              该时间范围内没有已提交的统计数据。请调整时间范围或点击“刷新”读取新的提交。
            </p>
            <div v-else class="h-item-list" role="group" aria-label="测量项多选">
              <label
                v-for="item in visibleItems"
                :key="item.tag"
                class="h-item-chip"
                :class="{ 'is-selected': selectedSet.has(item.tag) }"
                :data-testid="'history-item-row-' + item.tag"
              >
                <input
                  type="checkbox"
                  :data-testid="'history-item-' + item.tag"
                  :checked="selectedSet.has(item.tag)"
                  :disabled="!selectedSet.has(item.tag) && selectedTags.length >= MAX_SELECTED"
                  @change="toggleTag(item.tag)"
                />
                <span class="h-tag-swatch" :style="{ background: tagColor(item.tag) }" aria-hidden="true"></span>
                <span class="h-item-name">{{ item.name }} <code>{{ item.tag }}</code></span>
                <span class="h-item-meta">
                  {{ featureLabel(item.feature) }} · {{ item.unit || '无单位' }} · {{ formatCount(item.point_count) }} 点
                  <template v-if="item.versions.length"> · v{{ item.versions.join('/v') }}</template>
                </span>
              </label>
              <p v-if="!visibleItems.length" class="h-empty-inline">
                没有匹配“{{ itemFilter }}”的测量项。
              </p>
            </div>
          </section>

          <section
            v-if="itemsLoading && !items.length"
            class="h-state surface"
            data-testid="history-items-boot"
            role="status"
          >
            <span class="h-spinner" aria-hidden="true"></span>
            <h2>正在读取可回放的测量项…</h2>
          </section>

          <section
            v-else-if="!items.length"
            class="h-state surface"
            data-testid="history-range-empty-main"
          >
            <h2>该范围没有可回放的数据</h2>
            <p>选择其他时间范围（当前查询范围：{{ rangeLabel }}），或点击“刷新”读取新的提交。</p>
          </section>

          <section
            v-else-if="!selectedTags.length"
            class="h-state surface"
            data-testid="history-no-selection"
          >
            <h2>尚未选择测量项</h2>
            <p>请在上方“测量项”中勾选至少一路测量，或点击“全选”。每路会显示独立图表并共享同一时间轴。</p>
          </section>

          <div v-else class="h-workspace">
            <div class="h-main-col">
              <section class="h-toolbar surface" aria-label="视野与游标工具" data-testid="history-view-toolbar">
                <div class="h-view-line">
                  <span class="h-meta-label">视图</span>
                  <strong
                    data-testid="history-view-range"
                    :data-from="isoUtc(viewFrom)"
                    :data-to="isoUtc(viewTo)"
                    :data-base-from="isoUtc(baseFrom)"
                    :data-base-to="isoUtc(baseTo)"
                  >{{ fmtDateTime(viewFrom) }} → {{ fmtDateTime(viewTo) }}</strong>
                  <span class="h-view-span" data-testid="history-view-span">{{ fmtDuration(viewTo - viewFrom) }}</span>
                  <span v-if="viewZoomed" class="h-badge" data-testid="history-zoomed-badge">
                    已缩放 · 查询范围 {{ fmtDuration(baseTo - baseFrom) }}
                  </span>
                  <span v-else class="h-hint">多图共享 x 轴</span>
                  <span
                    v-if="seriesLoading"
                    class="h-inline-loading"
                    data-testid="history-series-loading"
                    role="status"
                  >
                    <span class="h-spinner" aria-hidden="true"></span>正在加载视图…
                  </span>
                </div>
                <div class="h-toolbar-actions">
                  <div class="h-btn-group" role="group" aria-label="缩放与平移（所有图同步）">
                    <button type="button" class="h-btn h-btn-small" data-testid="history-zoom-in" title="放大（+）" @click="zoomIn">
                      放大 +
                    </button>
                    <button type="button" class="h-btn h-btn-small" data-testid="history-zoom-out" title="缩小（−）" @click="zoomOut">
                      缩小 −
                    </button>
                    <button type="button" class="h-btn h-btn-small" data-testid="history-pan-left" title="向左平移（Shift+←）" @click="panLeft">
                      ← 左移
                    </button>
                    <button type="button" class="h-btn h-btn-small" data-testid="history-pan-right" title="向右平移（Shift+→）" @click="panRight">
                      右移 →
                    </button>
                    <button
                      type="button"
                      class="h-btn h-btn-small"
                      data-testid="history-reset-view"
                      :disabled="!viewZoomed"
                      title="重置视野（0）"
                      @click="resetView"
                    >
                      重置视野
                    </button>
                  </div>
                  <div class="h-btn-group" role="group" aria-label="游标与选区">
                    <button
                      type="button"
                      class="h-btn h-btn-small"
                      data-testid="history-unpin"
                      :disabled="!isPinned"
                      @click="unpinCursor"
                    >
                      取消固定
                    </button>
                    <button
                      type="button"
                      class="h-btn h-btn-small"
                      data-testid="history-clear-selection"
                      :disabled="!selection"
                      @click="clearSelection"
                    >
                      清除选区
                    </button>
                  </div>
                </div>
                <p class="h-toolbar-hint">
                  滚轮缩放 · 拖拽选区统计 · 单击固定游标 · Shift+拖拽 / 中键拖动平移。键盘：←/→ 移动游标、Shift+←/→ 平移、+/− 缩放、0 重置、Esc 清除选区或取消固定。
                  <span v-if="selectionAnchor !== null" data-testid="history-anchor-note">
                    选区起点：{{ fmtTime(selectionAnchor) }}，把游标移到终点后点击“设为选区终点并统计”。
                  </span>
                </p>
              </section>

              <section
                v-if="seriesError"
                class="h-state h-state-error surface"
                role="alert"
                data-testid="history-series-error"
              >
                <h2>读取曲线数据失败</h2>
                <p>{{ seriesError }}</p>
                <p class="h-hint">只读接口请求未成功；不会自动重试或写入。可点击下方按钮重新读取。</p>
                <button type="button" class="h-btn h-btn-primary" data-testid="history-series-retry" @click="loadSeries">
                  重试读取曲线
                </button>
              </section>

              <template v-else>
                <section
                  v-if="!series && seriesLoading"
                  class="h-state surface"
                  data-testid="history-series-initial-loading"
                  role="status"
                >
                  <span class="h-spinner" aria-hidden="true"></span>
                  <h2>正在加载所选测量的曲线…</h2>
                  <p class="h-hint">只读请求 /api/history/series；不连接实时流。</p>
                </section>

                <template v-else>
                  <article
                    v-for="entry in chartEntries"
                    :key="entry.item.tag"
                    class="h-chart-card surface"
                    :data-testid="'history-card-' + entry.item.tag"
                  >
                    <header class="h-chart-head">
                      <span class="h-tag-swatch" :style="{ background: 'var(--h-tag-' + (entry.colorIndex % 8) + ')' }" aria-hidden="true"></span>
                      <h3>{{ entry.item.name }} <code>{{ entry.item.tag }}</code></h3>
                      <span class="h-pill">{{ featureLabel(entry.item.feature) }}</span>
                      <span class="h-pill">{{ entry.item.unit || '无单位' }}</span>
                      <span class="h-chart-count">
                        {{ formatCount(entry.seriesItem.points.length) }} 点
                        <template v-if="hasMerged(entry.item)"> · 已按显示宽度合并</template>
                      </span>
                      <span v-if="seriesLoading" class="h-chart-updating">更新中…</span>
                    </header>
                    <HistoryChart
                      :item="entry.seriesItem"
                      :feedback="feedbackAll"
                      :device-events="deviceEvents"
                      :worker-order="workerOrderList"
                      :color-index="entry.colorIndex"
                      :view-from="viewFrom"
                      :view-to="viewTo"
                      :cursor-time="cursorTime"
                      :pinned="isPinned"
                      :selection="selection"
                      :theme="dark ? 'dark' : 'light'"
                      :latest-committed-ms="latestCommittedMs"
                      @hover="setHover"
                      @pick="pinCursor"
                      @select="makeSelection"
                      @zoom="applyZoom"
                      @pan="panBy"
                    />
                    <p v-if="hasMerged(entry.item)" class="h-chart-note">
                      当前视野为合并显示（每路最多 {{ MAX_POINTS }} 点）；放大后将重新读取更细的原始统计点。合并按有效样本数加权，不跨定义、分段或缺口。
                    </p>
                  </article>

                  <p
                    v-if="loadingPlaceholders.length && seriesLoading"
                    class="h-placeholder"
                    data-testid="history-series-placeholder"
                    role="status"
                  >
                    <span class="h-spinner" aria-hidden="true"></span>
                    正在加载：{{ loadingPlaceholders.map((item) => item.name).join('、') }}…
                  </p>

                  <p
                    v-if="!seriesLoading && missingSeriesTags.length"
                    class="h-placeholder"
                    data-testid="history-series-missing"
                  >
                    服务端未返回这些测量的统计数据：{{ missingSeriesTags.join('、') }}（范围内可能没有已提交统计）。
                  </p>

                  <section
                    v-if="!seriesLoading && chartEntries.length === 0 && !missingSeriesTags.length"
                    class="h-state surface"
                    data-testid="history-series-empty"
                  >
                    <h2>没有可显示的曲线</h2>
                    <p>所选测量在此视图内没有已提交的统计点。可重置视野或调整时间范围。</p>
                  </section>
                </template>
              </template>

              <section class="h-legend surface" aria-labelledby="h-legend-title" data-testid="history-legend">
                <h2 id="h-legend-title">图例与断线规则</h2>
                <div class="h-legend-grid">
                  <div class="h-legend-group">
                    <h3>曲线与区间</h3>
                    <ul class="h-legend-list">
                      <li><span class="h-lg-line" :style="{ background: 'var(--h-tag-0)' }" aria-hidden="true"></span>均值线（每点均值）</li>
                      <li><span class="h-lg-band h-lg-env" aria-hidden="true"></span>min–max 包络（区间极值；游标读数给出极值，选区统计给出极值及时间）</li>
                      <li><span class="h-lg-band h-lg-sigma" aria-hidden="true"></span>±1σ 带（区间总体标准差；仅在有方差的点上有厚度）</li>
                      <li><span class="h-lg-dash" :style="{ borderColor: 'var(--h-target-0)' }" aria-hidden="true"></span>按 Worker 分段的设定值目标线（虚线；颜色对应 Worker，分段随目标/状态变化）</li>
                      <li><span class="h-lg-band h-lg-fault" aria-hidden="true"></span>设备故障区间 · <span class="h-lg-mark h-lg-fault">▼</span> 故障标记 · <span class="h-lg-mark h-lg-ok">●</span> 恢复标记</li>
                      <li><span class="h-lg-band h-lg-gap" aria-hidden="true"></span>缺口图带（类型与出现次数见右侧；同一区间多种缺口合并显示）</li>
                      <li><span class="h-lg-band h-lg-invalid" aria-hidden="true"></span>无效样本 / 无有效样本区间（底边短线；无均值处不连接、不补值）</li>
                      <li><span class="h-lg-dash h-lg-defbreak" aria-hidden="true"></span>定义变化断线 · <span class="h-lg-dash h-lg-segbreak" aria-hidden="true"></span>分段/会话变化断线（不跨段连线）</li>
                    </ul>
                  </div>
                  <div class="h-legend-group">
                    <h3>缺口类型（当前视图所选数据）</h3>
                    <ul class="h-legend-list h-gap-list">
                      <li
                        v-for="kind in GAP_KIND_ORDER"
                        :key="kind"
                        :data-testid="'gap-legend-' + kind"
                        :data-count="gapCounts[kind] ?? 0"
                        :class="{ 'is-present': (gapCounts[kind] ?? 0) > 0 }"
                      >
                        <span class="h-gap-swatch" :class="'tone-' + gapKindTone(kind)" aria-hidden="true"></span>
                        <strong>{{ gapKindLabel(kind) }}</strong>
                        <span class="h-gap-desc">{{ gapKindDescription(kind) }}</span>
                        <span class="h-gap-count">{{ gapCounts[kind] ?? 0 }}</span>
                      </li>
                    </ul>
                    <p class="h-hint">
                      统计点在定义版本（session_id + tag_version）、分段（segment_id）、缺口（gap_flags）或区间不连续处断开；不把缺口连成直线，也不重复填入上次读数。
                    </p>
                    <h3>反馈状态带</h3>
                    <ul class="h-legend-list h-status-legend">
                      <li><span class="h-status-swatch tone-ok" aria-hidden="true"></span>运行中</li>
                      <li><span class="h-status-swatch tone-warn" aria-hidden="true"></span>已暂停（原因见游标读数与事件列表）</li>
                      <li><span class="h-status-swatch tone-idle" aria-hidden="true"></span>空闲</li>
                      <li class="h-legend-note">每行对应一个 Worker；目标线按 Worker 的当前有效设定值分段。</li>
                    </ul>
                  </div>
                </div>
              </section>

              <section class="h-panel surface" aria-labelledby="h-events-title" data-testid="history-events-panel">
                <header class="h-panel-head">
                  <h2 id="h-events-title">反馈与设备事件（当前视图）</h2>
                </header>
                <h3>反馈任务分段</h3>
                <div v-if="!viewFeedback.length" class="h-panel-empty" data-testid="history-events-empty">
                  当前视图内没有反馈状态记录；不推断任务状态。
                </div>
                <ul v-else class="h-event-list">
                  <li
                    v-for="(entry, index) in viewFeedback"
                    :key="entry.worker_id + '-' + entry.valid_from_utc + '-' + index"
                    class="h-event-row"
                    :data-testid="'history-feedback-' + entry.worker_id + '-' + index"
                    :data-status="entry.status"
                  >
                    <span class="h-dot" :class="deviceToneClass(feedbackStatusInfo(entry.status).tone)" aria-hidden="true"></span>
                    <div>
                      <p>
                        <strong>{{ entry.worker_id }}</strong> · {{ feedbackStatusInfo(entry.status).label }}
                        <span class="h-meta-sub">→ {{ itemName(entry.measurement_key) }}</span>
                      </p>
                      <p class="h-meta-sub">
                        {{ fmtShort(parseTime(entry.valid_from_utc)) }} → {{ entry.valid_to_utc ? fmtShort(parseTime(entry.valid_to_utc)) : '至今' }}
                        <template v-if="entry.preset_value !== null">
                          · 目标
                          <strong :style="{ color: workerColor(entry.worker_id) }">{{ formatValue(entry.preset_value, unitOf(entry.measurement_key)) }}</strong>
                        </template>
                      </p>
                      <p v-if="entry.stop_reason" class="h-row-note">原因：{{ entry.stop_reason }}</p>
                      <p v-if="entry.chain_type && entry.chain_type !== 'none'" class="h-meta-sub">
                        链路 {{ entry.chain_type }}<template v-if="entry.target_info"> · {{ entry.target_info }}</template>
                      </p>
                      <button
                        type="button"
                        class="h-link-btn"
                        :data-testid="'history-jump-' + entry.worker_id + '-' + index"
                        @click="pinAt(parseTime(entry.valid_from_utc))"
                      >
                        把游标移到该段起点
                      </button>
                    </div>
                  </li>
                </ul>
                <h3>设备事件</h3>
                <div v-if="!viewDeviceEvents.length" class="h-panel-empty" data-testid="history-device-events-empty">
                  当前视图内没有设备事件记录；不推断设备状态。
                </div>
                <ul v-else class="h-event-list">
                  <li
                    v-for="(event, index) in viewDeviceEvents"
                    :key="event.effective_from_utc + '-' + index"
                    class="h-event-row"
                    :data-testid="'history-device-event-' + index"
                    :data-state="event.state"
                    :data-fault="isFaultEvent(event) ? 'true' : 'false'"
                  >
                    <span class="h-dot" :class="deviceToneClass(deviceStateInfo(event.state).tone)" aria-hidden="true"></span>
                    <div>
                      <p>
                        <strong>{{ deviceStateInfo(event.state).label }}</strong>
                        <span class="h-meta-sub">
                          第 {{ event.generation }} 代 · {{ event.source || '来源未知' }}
                          <template v-if="event.recovery_attempt"> · 重连 {{ event.recovery_attempt }} 次</template>
                        </span>
                        <span v-if="isFaultEvent(event)" class="h-badge h-badge-danger">故障</span>
                        <span v-else-if="event.requires_attention" class="h-badge h-badge-warn">需关注</span>
                      </p>
                      <p class="h-meta-sub">
                        {{ fmtDateTime(parseTime(event.effective_from_utc)) }} · 观察于 {{ fmtShort(parseTime(event.observed_at_utc)) }}
                        <template v-if="event.incident_id"> · incident {{ event.incident_id }}</template>
                      </p>
                      <p v-if="event.message" class="h-row-note">{{ event.message }}</p>
                      <button type="button" class="h-link-btn" @click="pinAt(parseTime(event.effective_from_utc))">
                        把游标移到该事件
                      </button>
                    </div>
                  </li>
                </ul>
                <p class="h-hint">
                  反馈状态来自记录时的反馈快照区间（可能合并中间变化，不宣称完整指令审计）；设备事件以服务端记录的生效/观察时间为准。列表仅显示当前视图覆盖的记录，缩放或重置视野可查看其他时段。
                </p>
              </section>
            </div>

            <aside class="h-side-col" aria-label="游标、生效定义与选区统计">
              <section class="h-panel surface" aria-labelledby="h-cursor-title" data-testid="history-cursor-panel">
                <header class="h-panel-head">
                  <h2 id="h-cursor-title">游标读数与生效定义</h2>
                  <span v-if="isPinned" class="h-badge h-badge-pin" data-testid="history-pinned-badge">已固定</span>
                  <span v-else-if="cursorTime !== null" class="h-badge">悬停</span>
                </header>
                <div v-if="cursorTime === null" class="h-panel-empty" data-testid="history-cursor-empty">
                  将鼠标移到任意图上查看该时刻的读数；单击图面可固定游标（Esc 解除）。也可用 ←/→ 键移动固定游标。生效定义会随游标时刻切换，而不是只显示最新版本。
                </div>
                <template v-else>
                  <div class="h-cursor-time">
                    <strong data-testid="history-cursor-time">{{ fmtDateTime(cursorTime) }}</strong>
                    <span class="h-meta-sub">{{ fmtUtc(cursorTime) }}</span>
                    <button v-if="isPinned" type="button" class="h-link-btn" data-testid="history-cursor-unpin" @click="unpinCursor">
                      取消固定
                    </button>
                  </div>
                  <p v-if="cursorAfterCommit" class="h-inline-warn" data-testid="history-cursor-future">
                    游标晚于最后提交时间：此后的数据尚未提交、不可见；以下仅展示该时刻已记录的区间末定义，不读取内存数据。
                  </p>
                  <div
                    class="h-cursor-device"
                    data-testid="history-cursor-device"
                    :data-known="cursorDevice ? 'true' : 'false'"
                    :data-state="cursorDevice?.state ?? ''"
                  >
                    <span class="h-meta-label">设备</span>
                    <template v-if="cursorDevice">
                      <span class="h-dot" :class="deviceToneClass(deviceStateInfo(cursorDevice.state).tone)" aria-hidden="true"></span>
                      <strong>{{ deviceStateInfo(cursorDevice.state).label }}</strong>
                      <span class="h-meta-sub">
                        第 {{ cursorDevice.generation }} 代 · {{ cursorDevice.source || '来源未知' }}
                        <template v-if="cursorDevice.recovery_attempt"> · 重连 {{ cursorDevice.recovery_attempt }} 次</template>
                      </span>
                      <span v-if="cursorDevice.message" class="h-device-message">{{ cursorDevice.message }}</span>
                      <span v-if="cursorDevice.incident_id" class="h-meta-sub">incident {{ cursorDevice.incident_id }}</span>
                    </template>
                    <span v-else class="h-meta-sub">该时刻及已记录的范围内没有设备事件（不推断设备状态）。</span>
                  </div>
                  <div class="h-cursor-rows">
                    <article
                      v-for="row in cursorRows"
                      :key="'cursor-' + row.tag"
                      class="h-cursor-row"
                      :data-testid="'history-cursor-row-' + row.tag"
                      :data-found="row.point ? 'true' : 'false'"
                    >
                      <header>
                        <span class="h-tag-swatch" :style="{ background: 'var(--h-tag-' + (row.colorIndex % 8) + ')' }" aria-hidden="true"></span>
                        <h3>{{ row.name }} <code>{{ row.tag }}</code></h3>
                        <span v-if="row.definition" class="h-pill">定义 v{{ row.definition.version }}</span>
                      </header>
                      <template v-if="row.point && row.point.mean !== null">
                        <dl class="h-kv">
                          <div>
                            <dt>均值</dt>
                            <dd :data-testid="'history-cursor-mean-' + row.tag"><strong>{{ formatValue(row.point.mean, row.unit) }}</strong></dd>
                          </div>
                          <div><dt>±1σ</dt><dd>{{ formatValue(row.point.std, row.unit) }}</dd></div>
                          <div>
                            <dt>min – max</dt>
                            <dd>{{ formatValue(row.point.min, row.unit) }} – {{ formatValue(row.point.max, row.unit) }}</dd>
                          </div>
                          <div>
                            <dt>统计区间</dt>
                            <dd>
                              {{ fmtShort(parseTime(row.point.start_utc)) }} → {{ fmtShort(parseTime(row.point.end_utc)) }}
                              <template v-if="(row.point.merged_count ?? 1) > 1"> · 合并 {{ row.point.merged_count }} 点</template>
                            </dd>
                          </div>
                          <div>
                            <dt>样本</dt>
                            <dd>有效 {{ formatCount(row.point.valid_count) }} · 无效 {{ formatCount(row.point.invalid_count) }}</dd>
                          </div>
                          <div>
                            <dt>版本 / 分段</dt>
                            <dd>v{{ row.point.tag_version }} · r{{ row.point.revision }} · <code>{{ row.point.segment_id || '—' }}</code></dd>
                          </div>
                        </dl>
                        <p
                          v-if="combinedIssueNotes(row.point)"
                          class="h-row-note"
                          :data-testid="'history-cursor-issues-' + row.tag"
                        >
                          {{ combinedIssueNotes(row.point) }}
                        </p>
                        <p v-if="(row.point.merged_count ?? 1) > 1" class="h-row-note">
                          该点是合并区间统计：均值/σ 按有效样本数加权，极值为全局极值；精确统计请用选区调用 summary。
                        </p>
                      </template>
                      <p
                        v-else
                        class="h-row-note h-row-note-missing"
                        :data-testid="'history-cursor-missing-' + row.tag"
                      >
                        该时刻没有统计点（可能位于缺口、无样本区间或尚未覆盖）。不以上一读数填充。
                      </p>
                      <div class="h-cursor-feedback" :data-testid="'history-cursor-feedback-' + row.tag">
                        <template v-if="row.feedback.length">
                          <p v-for="fb in row.feedback" :key="fb.worker_id + '@' + fb.valid_from_utc" class="h-fb-line">
                            <span class="h-dot" :class="deviceToneClass(feedbackStatusInfo(fb.status).tone)" aria-hidden="true"></span>
                            <strong>{{ fb.worker_id }}</strong> · {{ feedbackStatusInfo(fb.status).label }}
                            <template v-if="fb.preset_value !== null"> · 目标 {{ formatValue(fb.preset_value, row.unit) }}</template>
                            <template v-if="fb.stop_reason"> · 原因：{{ fb.stop_reason }}</template>
                            <template v-if="fb.chain_type && fb.chain_type !== 'none'"> · 链路 {{ fb.chain_type }}</template>
                          </p>
                        </template>
                        <p v-else class="h-row-note">该时刻没有该测量的反馈任务记录。</p>
                      </div>
                    </article>
                  </div>

                  <div class="h-defs" data-testid="history-definitions">
                    <h3>生效定义（游标时刻）</h3>
                    <article
                      v-for="view in definitionViews"
                      :key="'def-' + view.tag"
                      class="h-def-card"
                      :data-testid="'history-definition-' + view.tag"
                      :data-version="view.active ? view.active.version : ''"
                      :data-session="view.active ? view.active.session_id : ''"
                    >
                      <header>
                        <span class="h-tag-swatch" :style="{ background: 'var(--h-tag-' + (view.colorIndex % 8) + ')' }" aria-hidden="true"></span>
                        <h4>{{ view.name }} <code>{{ view.tag }}</code></h4>
                      </header>
                      <template v-if="view.active">
                        <dl class="h-kv h-kv-def">
                          <div>
                            <dt>特征</dt>
                            <dd :data-testid="'history-def-feature-' + view.tag">{{ featureLabel(view.active.feature) }}</dd>
                          </div>
                          <div>
                            <dt>通道 / 窗口</dt>
                            <dd :data-testid="'history-def-window-' + view.tag">
                              <template v-if="view.active.feature === 'Ratio'">—（Ratio 无独立时间窗）</template>
                              <template v-else>
                                {{ view.active.channel >= 0 ? 'CH' + (view.active.channel + 1) : '—' }} ·
                                {{ formatNumber(view.active.start_ms, 1) }}–{{ formatNumber(view.active.end_ms, 1) }} ms
                              </template>
                            </dd>
                          </div>
                          <div v-if="view.active.feature === 'Ratio'">
                            <dt>Ratio 来源</dt>
                            <dd :data-testid="'history-def-ratio-' + view.tag">
                              <code>{{ view.active.numerator_tag || '—' }}</code> ÷
                              <code>{{ view.active.denominator_tag || '—' }}</code>
                              <span class="h-hint">（{{ sourceName(view.active.numerator_tag) }} ÷ {{ sourceName(view.active.denominator_tag) }}）</span>
                            </dd>
                          </div>
                          <div>
                            <dt>平台检查</dt>
                            <dd>
                              {{ view.active.plateau_check ? `开启 · ±${formatNumber(view.active.plateau_abs_v, 4)} / ${formatNumber(view.active.plateau_rel * 100, 2)}%` : '关闭' }}
                            </dd>
                          </div>
                          <div>
                            <dt>版本 / revision</dt>
                            <dd :data-testid="'history-def-version-' + view.tag">v{{ view.active.version }} · revision {{ view.active.revision }}</dd>
                          </div>
                          <div><dt>应用会话</dt><dd><code>{{ view.active.session_id || '—' }}</code></dd></div>
                          <div>
                            <dt>有效区间</dt>
                            <dd :data-testid="'history-def-valid-' + view.tag">
                              {{ fmtDateTime(parseTime(view.active.valid_from_utc)) }} →
                              {{ view.active.valid_to_utc ? fmtDateTime(parseTime(view.active.valid_to_utc)) : '至今（未关闭）' }}
                            </dd>
                          </div>
                          <div><dt>观察时间</dt><dd>{{ fmtDateTime(parseTime(view.active.observed_at_utc)) }}</dd></div>
                          <div v-if="view.active.semantic"><dt>语义</dt><dd>{{ view.active.semantic }}</dd></div>
                        </dl>
                        <p class="h-row-note">定义来自记录时保存的不可变快照；游标落在旧版本区间时不会套用新定义。</p>
                      </template>
                      <p
                        v-else
                        class="h-row-note h-row-note-missing"
                        :data-testid="'history-def-missing-' + view.tag"
                      >
                        该时刻没有生效定义记录（可能尚未生效、已删除或未覆盖）。不猜测定义，也不套用最新版本。
                      </p>
                      <div v-if="view.versions.length" class="h-def-versions" :data-testid="'history-def-versions-' + view.tag">
                        <span class="h-meta-label">视图内版本</span>
                        <span
                          v-for="(definition, index) in view.versions"
                          :key="definition.session_id + ':' + definition.version + ':' + definition.valid_from_utc"
                          class="h-def-version-chip"
                          :class="{
                            'is-active':
                              view.active !== null &&
                              definition.session_id === view.active.session_id &&
                              definition.version === view.active.version,
                          }"
                          :data-testid="'history-def-version-chip-' + view.tag + '-' + index"
                        >
                          v{{ definition.version }}
                          <template v-if="definition.feature === 'Ratio'"> · Ratio</template>
                          <template v-else-if="definition.feature"> · {{ definition.feature }}</template>
                          <span class="h-def-version-range">
                            {{ fmtShort(parseTime(definition.valid_from_utc)) }} → {{ definition.valid_to_utc ? fmtShort(parseTime(definition.valid_to_utc)) : '至今' }}
                          </span>
                        </span>
                      </div>
                    </article>
                  </div>
                </template>
              </section>

              <section class="h-panel surface" aria-labelledby="h-summary-title" data-testid="history-summary-panel">
                <header class="h-panel-head">
                  <h2 id="h-summary-title">选区统计</h2>
                  <span v-if="selection" class="h-badge">summary</span>
                </header>
                <div class="h-selection-tools">
                  <button
                    type="button"
                    class="h-btn h-btn-small"
                    data-testid="selection-start"
                    :disabled="cursorTime === null"
                    @click="setSelectionStart"
                  >
                    以游标为选区起点
                  </button>
                  <button
                    type="button"
                    class="h-btn h-btn-small"
                    data-testid="selection-end"
                    :disabled="selectionAnchor === null || cursorTime === null"
                    @click="setSelectionEnd"
                  >
                    设为选区终点并统计
                  </button>
                </div>
                <p v-if="selectionAnchor !== null" class="h-hint" data-testid="history-selection-anchor">
                  已设起点 {{ fmtDateTime(selectionAnchor) }}；用 ←/→ 把游标移到终点后点击“设为选区终点并统计”，或直接在图上拖拽。
                </p>
                <p v-if="selectionError" class="h-error-text" role="alert" data-testid="history-selection-error">
                  {{ selectionError }}
                </p>
                <div v-if="!selection" class="h-panel-empty" data-testid="history-summary-empty">
                  在任意图上拖拽选择时间区间（或用上方“以游标为选区起点 / 终点”），将调用服务端 summary 对所选路与选区做加权统计。统计针对已提交的原始统计行，不按显示合并点估算。
                </div>
                <template v-else>
                  <div class="h-selection-head">
                    <strong data-testid="history-selection-range">{{ fmtDateTime(selection.from) }} → {{ fmtDateTime(selection.to) }}</strong>
                    <span class="h-meta-sub">（{{ fmtDuration(selection.to - selection.from) }} · {{ fmtUtc(selection.from) }} 起）</span>
                    <button type="button" class="h-link-btn" data-testid="history-selection-clear" @click="clearSelection">
                      清除选区
                    </button>
                  </div>
                  <p v-if="summaryLoading" class="h-inline-loading" data-testid="history-summary-loading" role="status">
                    <span class="h-spinner" aria-hidden="true"></span>正在统计选区…
                  </p>
                  <div v-else-if="summaryError" class="h-alert h-alert-danger" role="alert" data-testid="history-summary-error">
                    <span>选区统计失败：{{ summaryError }}</span>
                    <button type="button" class="h-btn h-btn-small" data-testid="history-summary-retry" @click="loadSummary">
                      重试统计
                    </button>
                  </div>
                  <template v-else-if="summary">
                    <article
                      v-for="row in summaryRows"
                      :key="'summary-' + row.item.tag"
                      class="h-summary-item"
                      :data-testid="'history-summary-item-' + row.item.tag"
                      :data-has-data="row.row && row.row.mean !== null ? 'true' : 'false'"
                    >
                      <header>
                        <span class="h-tag-swatch" :style="{ background: tagColor(row.item.tag) }" aria-hidden="true"></span>
                        <h3>{{ row.item.name }} <code>{{ row.item.tag }}</code></h3>
                        <span class="h-pill">{{ row.item.unit || '无单位' }}</span>
                      </header>
                      <template v-if="row.row">
                        <dl class="h-kv h-kv-summary">
                          <div>
                            <dt>有效 / 无效</dt>
                            <dd :data-testid="'summary-counts-' + row.item.tag">
                              <strong>{{ formatCount(row.row.valid_count) }}</strong> / {{ formatCount(row.row.invalid_count) }} 样本
                            </dd>
                          </div>
                          <div>
                            <dt>原始统计行</dt>
                            <dd>{{ formatCount(row.row.point_count) }} 行 · 不完整 {{ formatCount(row.row.incomplete_count) }} 行</dd>
                          </div>
                          <div>
                            <dt>均值</dt>
                            <dd :data-testid="'summary-mean-' + row.item.tag"><strong>{{ formatValue(row.row.mean, row.item.unit) }}</strong></dd>
                          </div>
                          <div>
                            <dt>总体标准差 σ</dt>
                            <dd :data-testid="'summary-std-' + row.item.tag">{{ formatValue(row.row.std, row.item.unit) }}</dd>
                          </div>
                          <div>
                            <dt>最小值</dt>
                            <dd :data-testid="'summary-min-' + row.item.tag">
                              {{ formatValue(row.row.min, row.item.unit) }}
                              <span class="h-meta-sub">@ {{ fmtDateTime(parseTime(row.row.min_at_utc)) }}</span>
                            </dd>
                          </div>
                          <div>
                            <dt>最大值</dt>
                            <dd :data-testid="'summary-max-' + row.item.tag">
                              {{ formatValue(row.row.max, row.item.unit) }}
                              <span class="h-meta-sub">@ {{ fmtDateTime(parseTime(row.row.max_at_utc)) }}</span>
                            </dd>
                          </div>
                          <div>
                            <dt>数据跨度</dt>
                            <dd>
                              {{ row.row.start_utc ? fmtShort(parseTime(row.row.start_utc)) : '—' }} →
                              {{ row.row.end_utc ? fmtShort(parseTime(row.row.end_utc)) : '—' }}
                            </dd>
                          </div>
                        </dl>
                        <p v-if="row.row.mean === null" class="h-row-note h-row-note-missing">
                          选区内没有有效样本，无可计算均值/标准差（数值保持为空，不补 0、不沿用旧值）。
                        </p>
                        <p v-else class="h-row-note">
                          有效/无效计数、均值与总体标准差由服务端按有效样本数加权重算；极值取选区内的全局极值及采集时间。
                        </p>
                      </template>
                      <p v-else class="h-row-note h-row-note-missing">summary 未返回该路（可能没有已提交的统计行）。</p>
                    </article>
                    <p class="h-hint">选区统计不跨定义语义作额外解释；涉及的定义：</p>
                    <ul class="h-summary-defs" data-testid="history-summary-definitions">
                      <li
                        v-for="entry in selectionDefs"
                        :key="'sdef-' + entry.item.tag"
                        :data-testid="'history-summary-def-' + entry.item.tag"
                      >
                        <strong>{{ entry.item.name }}</strong>：
                        <template v-if="entry.defs.length">
                          <span
                            v-for="(definition, index) in entry.defs"
                            :key="definition.session_id + ':' + definition.version + ':' + definition.valid_from_utc + ':' + index"
                            class="h-def-version-chip"
                            :data-testid="'history-summary-def-chip-' + entry.item.tag + '-' + index"
                          >
                            v{{ definition.version }} · {{ featureLabel(definition.feature) }} · rev {{ definition.revision }} ·
                            {{ fmtShort(parseTime(definition.valid_from_utc)) }} → {{ definition.valid_to_utc ? fmtShort(parseTime(definition.valid_to_utc)) : '至今' }}
                          </span>
                        </template>
                        <span v-else class="h-hint">该选区未覆盖定义记录</span>
                      </li>
                    </ul>
                  </template>
                </template>

                <div class="h-export" data-testid="history-export">
                  <a
                    v-if="csvHref"
                    class="h-btn h-btn-primary h-export-link"
                    :class="{ 'is-busy': csvBusy }"
                    data-testid="history-csv"
                    :href="csvHref"
                    :download="csvFilename"
                    :aria-disabled="csvBusy ? 'true' : 'false'"
                    @click.prevent="downloadCsv"
                  >
                    导出 CSV（{{ selection ? '选区' : '当前查询范围' }}）
                  </a>
                  <span v-else class="h-hint">选择至少一路测量并设定有效范围后可导出 CSV。</span>
                  <span class="h-hint">
                    范围：{{ fmtDateTime(csvRange.from) }} → {{ fmtDateTime(csvRange.to) }}（{{ fmtDuration(csvRange.to - csvRange.from) }}）；所选 {{ selectedTags.length }} 路；导出原始统计点（不按显示合并）。
                  </span>
                  <span v-if="csvBusy" class="h-inline-loading" role="status"><span class="h-spinner" aria-hidden="true"></span>正在导出…</span>
                  <p v-if="csvError" class="h-error-text" role="alert" data-testid="history-csv-error">{{ csvError }}</p>
                </div>
              </section>

            </aside>
          </div>
        </template>
      </template>
    </main>

    <footer class="h-foot">
      <span>ART Oscilloscope · 测量历史回放（只读）</span>
      <span>只读接口：<code>/api/history/meta</code>、<code>items</code>、<code>series</code>、<code>summary</code>、<code>export.csv</code>；不请求实时状态、反馈或流接口，不发送写请求。</span>
      <span v-if="meta">历史目录：<code>{{ meta.directory || '—' }}</code></span>
    </footer>
  </div>
</template>
