/**
 * 独立回放的数据推导（纯函数）：按时间定位统计点/生效定义/反馈/设备事件，
 * 以及按契约规则拆分可连线区间。只读展示，不修改接口数据、不猜测缺失定义。
 */
import type {
  DeviceEvent,
  FeedbackInterval,
  HistoryDefinition,
  HistoryGap,
  HistoryPoint,
  SeriesItem,
} from './types';
import { parseTime } from './format';

/** gap_flags 位与缺口类型（与实现约定一致）。 */
export const GAP_BITS: readonly { bit: number; kind: string }[] = [
  { bit: 1, kind: 'queue_drop' },
  { bit: 2, kind: 'sequence_gap' },
  { bit: 4, kind: 'acquisition_interrupt' },
  { bit: 8, kind: 'no_samples' },
  { bit: 16, kind: 'unknown_definition' },
  { bit: 32, kind: 'clock_jump' },
];

export function gapKindsFromFlags(flags: number): string[] {
  const value = Number.isFinite(flags) ? flags : 0;
  return GAP_BITS.filter((entry) => (value & entry.bit) !== 0).map((entry) => entry.kind);
}

export interface DefinitionRef {
  session_id: string;
  version: number;
}

/** 定义/曲线段身份：session_id + tag_version（应用重启后 version 可重新从 1 开始）。 */
export function defKey(ref: DefinitionRef): string {
  return `${String(ref.session_id ?? '')}:${ref.version}`;
}

export function sortDefinitions(definitions: HistoryDefinition[]): HistoryDefinition[] {
  return [...definitions].sort((a, b) => {
    const af = parseTime(a.valid_from_utc) ?? 0;
    const bf = parseTime(b.valid_from_utc) ?? 0;
    return af - bf || a.session_id.localeCompare(b.session_id) || a.version - b.version;
  });
}

/** 游标时刻的生效定义：valid_from <= t < valid_to；valid_to 为 null 表示仍未关闭。 */
export function activeDefinition(
  definitions: HistoryDefinition[],
  atMs: number,
): HistoryDefinition | null {
  let best: HistoryDefinition | null = null;
  let bestFrom = -Infinity;
  for (const definition of definitions) {
    const from = parseTime(definition.valid_from_utc);
    if (from === null || from > atMs) continue;
    const to = parseTime(definition.valid_to_utc);
    if (to !== null && atMs >= to) continue;
    if (from >= bestFrom) {
      best = definition;
      bestFrom = from;
    }
  }
  return best;
}

/** 与 [from,to) 有交集的已记录定义版本（可能包含 from 之前生效的版本）。 */
export function definitionsOverlapping(
  definitions: HistoryDefinition[],
  fromMs: number,
  toMs: number,
): HistoryDefinition[] {
  return sortDefinitions(
    definitions.filter((definition) => {
      const start = parseTime(definition.valid_from_utc);
      if (start === null || start >= toMs) return false;
      const end = parseTime(definition.valid_to_utc);
      return end === null || end > fromMs;
    }),
  );
}

/** 定位包含 t 的统计点（start <= t < end）；不在任何点内时返回 null（缺口/未覆盖）。 */
export function pointAt(points: HistoryPoint[], atMs: number): HistoryPoint | null {
  let lo = 0;
  let hi = points.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const point = points[mid];
    const start = parseTime(point.start_utc);
    const end = parseTime(point.end_utc);
    if (start === null || end === null) {
      lo = mid + 1;
      continue;
    }
    if (atMs < start) hi = mid - 1;
    else if (atMs >= end) lo = mid + 1;
    else return point;
  }
  return null;
}

/**
 * 是否允许相邻两点连线：
 * 同一 (session_id, tag_version, revision, segment_id)、同一分段、无缺口标记、连续且都有有效均值。
 * 定义变化、分段变化、缺口/无效区间与非连续区间一律断线；不把缺失区间连成直线。
 */
export function pointsConnectable(previous: HistoryPoint, next: HistoryPoint): boolean {
  if (
    previous.mean === null ||
    next.mean === null ||
    previous.valid_count <= 0 ||
    next.valid_count <= 0
  ) {
    return false;
  }
  if (previous.gap_flags !== 0 || next.gap_flags !== 0) return false;
  if (previous.session_id !== next.session_id) return false;
  if (previous.tag_version !== next.tag_version) return false;
  if (previous.revision !== next.revision) return false;
  if (previous.segment_id !== next.segment_id) return false;
  const prevEnd = parseTime(previous.end_utc);
  const nextStart = parseTime(next.start_utc);
  if (prevEnd === null || nextStart === null) return false;
  return Math.abs(nextStart - prevEnd) <= 1.5;
}

export function buildRuns(points: HistoryPoint[]): HistoryPoint[][] {
  const runs: HistoryPoint[][] = [];
  let current: HistoryPoint[] | null = null;
  for (const point of points) {
    if (current && pointsConnectable(current[current.length - 1], point)) {
      current.push(point);
    } else {
      current = [point];
      runs.push(current);
    }
  }
  return runs;
}

export interface BoundaryMark {
  at: number;
  kind: 'definition' | 'segment';
  label: string;
}

/** 相邻统计点之间的定义/分段边界（供图上断线标注）。 */
export function boundariesBetween(points: HistoryPoint[], fromMs: number, toMs: number): BoundaryMark[] {
  const marks: BoundaryMark[] = [];
  for (let i = 1; i < points.length; i += 1) {
    const previous = points[i - 1];
    const next = points[i];
    const at = parseTime(next.start_utc);
    if (at === null || at < fromMs || at > toMs) continue;
    const definitionChanged =
      previous.session_id !== next.session_id ||
      previous.tag_version !== next.tag_version ||
      previous.revision !== next.revision;
    const segmentChanged =
      previous.session_id !== next.session_id || previous.segment_id !== next.segment_id;
    if (definitionChanged) {
      marks.push({ at, kind: 'definition', label: `定义 v${next.tag_version}` });
    } else if (segmentChanged) {
      marks.push({
        at,
        kind: 'segment',
        label: next.session_id !== previous.session_id ? '应用会话/分段变化' : '分段变化',
      });
    }
  }
  return marks;
}

/** 缺口分组：把同一 [start,end) 的多种缺口（如采集中断 + 无样本）合并成一条图带。 */
export interface GapGroup {
  key: string;
  from: number;
  to: number;
  kinds: string[];
  endOpen: boolean;
}

export function groupGaps(gaps: HistoryGap[], viewFrom: number, viewTo: number): GapGroup[] {
  const groups = new Map<string, GapGroup>();
  for (const gap of gaps) {
    const start = parseTime(gap.start_utc);
    if (start === null) continue;
    const rawEnd = parseTime(gap.end_utc);
    const endOpen = rawEnd === null;
    const end = rawEnd ?? viewTo;
    if (end <= viewFrom || start >= viewTo) continue;
    const from = Math.max(start, viewFrom);
    const to = Math.min(end, viewTo);
    if (to <= from) continue;
    const key = `${gap.start_utc}|${gap.end_utc ?? 'open'}`;
    const existing = groups.get(key);
    if (existing) {
      if (!existing.kinds.includes(gap.kind)) existing.kinds.push(gap.kind);
    } else {
      groups.set(key, { key, from, to, kinds: [gap.kind], endOpen });
    }
  }
  return [...groups.values()].sort((a, b) => a.from - b.from);
}

/** 某个测量项在候选时刻的反馈区间（同一测量可被多个 Worker 订阅）。 */
export function feedbackForTagAt(
  feedback: FeedbackInterval[],
  tag: string,
  atMs: number,
): FeedbackInterval[] {
  return feedback
    .filter((entry) => {
      if (entry.measurement_key !== tag) return false;
      const from = parseTime(entry.valid_from_utc);
      if (from === null || from > atMs) return false;
      const to = parseTime(entry.valid_to_utc);
      return to === null || atMs < to;
    })
    .sort((a, b) => a.worker_id.localeCompare(b.worker_id));
}

export function feedbackForTag(feedback: FeedbackInterval[], tag: string): FeedbackInterval[] {
  return feedback.filter((entry) => entry.measurement_key === tag);
}

/** Worker 编号集合（稳定顺序，用于目标线/状态带配色）。 */
export function workerOrder(feedback: FeedbackInterval[]): string[] {
  return [...new Set(feedback.map((entry) => entry.worker_id))].sort((a, b) => a.localeCompare(b));
}

/** 截止 t 最近一条生效的设备事件（有效时间 <= t）。 */
export function deviceAt(events: DeviceEvent[], atMs: number): DeviceEvent | null {
  let best: DeviceEvent | null = null;
  let bestAt = -Infinity;
  for (const event of events) {
    const at = parseTime(event.effective_from_utc);
    if (at === null || at > atMs) continue;
    if (at >= bestAt) {
      best = event;
      bestAt = at;
    }
  }
  return best;
}

export function isFaultEvent(event: DeviceEvent): boolean {
  const state = String(event.state ?? '').trim().toLowerCase();
  return (
    event.requires_attention === true ||
    state === 'stalled' ||
    state === 'error' ||
    state === 'fatal' ||
    state === 'recovering'
  );
}

/** 设备事件按有效时间稳定排序。 */
export function sortDeviceEvents(events: DeviceEvent[]): DeviceEvent[] {
  return events
    .map((event, index) => ({ event, index, at: parseTime(event.effective_from_utc) ?? NaN }))
    .sort((a, b) => {
      const aOk = Number.isFinite(a.at);
      const bOk = Number.isFinite(b.at);
      if (!aOk && !bOk) return a.index - b.index;
      if (!aOk) return 1;
      if (!bOk) return -1;
      return a.at - b.at || a.index - b.index;
    })
    .map((entry) => entry.event);
}

export interface FaultSpan {
  from: number;
  to: number;
  event: DeviceEvent;
}

/** 故障区间：从故障事件开始，到下一事件（或视图结束）为止。 */
export function faultSpans(events: DeviceEvent[], fromMs: number, toMs: number): FaultSpan[] {
  const sorted = sortDeviceEvents(events).map((event) => ({
    event,
    at: parseTime(event.effective_from_utc),
  }));
  const spans: FaultSpan[] = [];
  for (let i = 0; i < sorted.length; i += 1) {
    const current = sorted[i];
    if (current.at === null || !isFaultEvent(current.event)) continue;
    const nextAt = i + 1 < sorted.length ? sorted[i + 1].at : null;
    const end = Math.min(nextAt ?? toMs, toMs);
    const start = Math.max(current.at, fromMs);
    if (end > start) spans.push({ from: start, to: end, event: current.event });
  }
  return spans;
}

export interface DeviceMark {
  at: number;
  event: DeviceEvent;
  recovery: boolean;
}

/** 视图内的故障标记与恢复标记。 */
export function deviceMarks(events: DeviceEvent[], fromMs: number, toMs: number): DeviceMark[] {
  const sorted = sortDeviceEvents(events);
  const marks: DeviceMark[] = [];
  for (let i = 0; i < sorted.length; i += 1) {
    const event = sorted[i];
    const at = parseTime(event.effective_from_utc);
    if (at === null || at < fromMs || at > toMs) continue;
    if (isFaultEvent(event)) {
      marks.push({ at, event, recovery: false });
    } else if (i > 0 && isFaultEvent(sorted[i - 1])) {
      marks.push({ at, event, recovery: true });
    }
  }
  return marks;
}

/**
 * 统计各缺口类型在当前所选数据中的出现次数：优先按缺口记录计（一条记录即一个缺口）；
 * 某类型完全没有缺口记录时，才回退统计带该 gap_flags 的统计点数，避免同一缺口被重复计数。
 */
export function gapKindCounts(items: SeriesItem[]): Record<string, number> {
  const counts: Record<string, number> = {};
  const kindsWithRecords = new Set<string>();
  for (const item of items) {
    for (const gap of item.gaps) {
      counts[gap.kind] = (counts[gap.kind] ?? 0) + 1;
      kindsWithRecords.add(gap.kind);
    }
  }
  for (const item of items) {
    for (const point of item.points) {
      for (const kind of gapKindsFromFlags(point.gap_flags)) {
        if (!kindsWithRecords.has(kind)) counts[kind] = (counts[kind] ?? 0) + 1;
      }
    }
  }
  return counts;
}

/** 每个统计点的无效样本/无效原因是否值得在游标里额外说明。 */
export function pointIssueNotes(point: HistoryPoint): string[] {
  const notes: string[] = [];
  const kinds = gapKindsFromFlags(point.gap_flags);
  if (kinds.length) notes.push(`缺口标记：${kinds.join('、')}`);
  if (point.invalid_count > 0) notes.push(`无效样本 ${point.invalid_count}`);
  return notes;
}
