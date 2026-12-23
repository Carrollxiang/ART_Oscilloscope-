/**
 * 独立测量历史回放前端的浏览器检查（只读、离线、合成 API）。
 *
 * 不启动真实实时服务、不连接 ART/设备/反馈目标、不访问真实历史库：
 *   - 启动一个仅监听 127.0.0.1 动态端口的静态 + 合成 `/api/history/*` 服务；
 *   - 用 playwright-core + 系统 Edge/Chrome 无头打开构建后的 `history.html`；
 *   - 覆盖空历史、跨月/长程多图、目标线/故障/缺口/定义变化、悬停与固定游标、生效定义、
 *     拖拽选区统计、CSV 链接/下载、缩放/平移/重置、自定义范围、多选、错误态、主题与桌面布局；
 *   - 断言未请求任何实时接口、未发送写请求、未建立 WebSocket、无 pageerror / 非预期 console error。
 *
 * 用法（构建到独立目录，避免覆盖既有 frontend/dist）：
 *   npm --prefix frontend run build -- --outDir C:\Temp\scope-history-dist
 *   $env:HISTORY_DIST='C:\Temp\scope-history-dist'; node frontend/scripts/history.mjs
 * 也可：node frontend/scripts/history.mjs --dist <构建目录>；缺省使用 frontend/dist。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
import { findBrowser } from './browser.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const distFlagIndex = args.indexOf('--dist');
const dist = path.resolve(
  (distFlagIndex >= 0 ? args[distFlagIndex + 1] : undefined) ||
    process.env.HISTORY_DIST ||
    path.resolve(here, '../dist'),
);
if (!fs.existsSync(path.join(dist, 'history.html'))) {
  console.error(`未找到构建产物 ${path.join(dist, 'history.html')}。`);
  console.error('请先构建到独立目录，再用 HISTORY_DIST（或 --dist）指向它：');
  console.error('  npm --prefix frontend run build -- --outDir <临时目录>');
  console.error("  $env:HISTORY_DIST='<临时目录>'; node frontend/scripts/history.mjs");
  process.exit(2);
}
const shots = fs.mkdtempSync(path.join(os.tmpdir(), 'scope-history-'));
console.log('构建目录', dist);
console.log('截图目录', shots);

const startedAt = Date.now();
let checks = 0;
const check = (value, message) => {
  assert.ok(value, message);
  checks += 1;
  console.log('  ✓ ' + message);
};
const checkEqual = (actual, expected, message) => {
  assert.equal(actual, expected, `${message}（actual=${JSON.stringify(actual)}, expected=${JSON.stringify(expected)}）`);
  checks += 1;
  console.log('  ✓ ' + message);
};
const checkIncludes = (text, needle, message) => {
  assert.ok(String(text).includes(needle), `${message}（未找到 ${JSON.stringify(needle)}；实际：${String(text).slice(0, 300)}）`);
  checks += 1;
  console.log('  ✓ ' + message);
};

// ---------------------------------------------------------------------------
// 合成历史数据（UTC；显示时区在浏览器侧设为 Asia/Shanghai）
// 让默认 24h 范围、7d 范围与自定义范围都跨过 2026-11-30 → 2026-12-01 的月界。
// ---------------------------------------------------------------------------
const iso = (ms) => new Date(ms).toISOString().replace(/\.000Z$/, 'Z');
const round = (value, digits = 6) => Math.round(value * 10 ** digits) / 10 ** digits;
const T = {
  dataStart: Date.parse('2026-11-20T00:00:00Z'),
  dataEnd: Date.parse('2026-12-01T06:00:00Z'),
  latestCommit: Date.parse('2026-12-01T06:00:00Z'),
  queueDrop: Date.parse('2026-11-30T23:00:00Z'),
  seqGap: Date.parse('2026-12-01T00:20:00Z'),
  // 故障区间必须落在默认 24h 窗口 [2026-11-30T06:00Z, 2026-12-01T06:00Z] 内。
  faultStart: Date.parse('2026-11-30T08:55:00Z'),
  recoveringAt: Date.parse('2026-11-30T08:58:00Z'),
  recover: Date.parse('2026-11-30T09:25:00Z'),
  defChange: Date.parse('2026-12-01T02:00:00Z'),
  unknownDef: Date.parse('2026-12-01T02:30:00Z'),
  invalidStart: Date.parse('2026-11-30T22:00:00Z'),
  invalidEnd: Date.parse('2026-11-30T22:02:00Z'),
  w0Pause: Date.parse('2026-12-01T03:00:00Z'),
  w0TargetChange: Date.parse('2026-12-01T03:30:00Z'),
  w1Pause: Date.parse('2026-12-01T04:00:00Z'),
  w1Resume: Date.parse('2026-12-01T05:00:00Z'),
  clockJump: Date.parse('2026-12-01T05:30:00Z'),
};
const SESSION = 'sess-a7f3c9';
const TAGS = [
  { tag: 'laser_power', name: '激光功率', unit: 'V', feature: 'Mean', channel: 5, startMs: 31, endMs: 39, base: 1.24, amp: 0.18, period: 6 * 3600e3, sigma: 0.045, env: 0.11, valid: 900 },
  { tag: 'ramp_ratio', name: 'RAMP 比值', unit: '', feature: 'Ratio', numerator: 'laser_power', denominator: 'cell_temp', base: 0.868, amp: 0.035, period: 4 * 3600e3, sigma: 0.012, env: 0.03, valid: 850 },
  { tag: 'cell_temp', name: '气室温度', unit: 'V', feature: 'Mean', channel: 9, startMs: 41, endMs: 49, base: 1.82, amp: 0.09, period: 8 * 3600e3, sigma: 0.03, env: 0.08, valid: 700 },
  { tag: 'detuning', name: '失谐监测', unit: 'V', feature: 'Vpp', channel: 2, startMs: 21, endMs: 29, base: 2.45, amp: 0.22, period: 5 * 3600e3, sigma: 0.06, env: 0.15, valid: 600 },
];
const tagCfg = (tag) => TAGS.find((entry) => entry.tag === tag);

function tagValue(cfg, at) {
  const phase = (2 * Math.PI * (at - T.dataStart)) / cfg.period;
  const drift = 0.03 * Math.sin((2 * Math.PI * (at - T.dataStart)) / (3 * 86400e3));
  const mean = cfg.base + cfg.amp * Math.sin(phase) + drift;
  const env = cfg.env * (0.85 + 0.15 * Math.sin(phase * 0.7 + 0.5));
  const sigma = cfg.sigma * (0.9 + 0.1 * Math.cos(phase * 1.3));
  return { mean, sigma, min: mean - env, max: mean + env };
}

function definition(cfg, options) {
  return {
    session_id: SESSION,
    tag: cfg.tag,
    version: options.version,
    revision: options.revision,
    name: cfg.name,
    unit: cfg.unit,
    feature: cfg.feature,
    channel: cfg.feature === 'Ratio' ? -1 : (options.channel ?? cfg.channel ?? -1),
    start_ms: cfg.feature === 'Ratio' ? 0 : (options.startMs ?? cfg.startMs ?? 0),
    end_ms: cfg.feature === 'Ratio' ? 0 : (options.endMs ?? cfg.endMs ?? 0),
    semantic: options.semantic ?? '',
    numerator_tag: cfg.numerator ?? '',
    denominator_tag: cfg.denominator ?? '',
    plateau_check: Boolean(options.plateauCheck),
    plateau_abs_v: 0.02,
    plateau_rel: 0.05,
    valid_from_utc: iso(options.from),
    valid_to_utc: options.to ? iso(options.to) : null,
    observed_at_utc: iso(options.from),
  };
}

const SEMANTICS = {
  laser_power: '激光功率监测',
  ramp_ratio: 'RAMP 归一化比值',
  cell_temp: '气室温度监测',
  detuning: '失谐监测',
};

function definitionsFor(cfg) {
  const baseFrom = Date.parse('2026-11-01T00:00:00Z');
  if (cfg.tag === 'laser_power') {
    return [
      definition(cfg, { version: 1, revision: 4, from: baseFrom, to: T.defChange, semantic: '激光功率（旧窗口）', plateauCheck: true }),
      definition(cfg, { version: 2, revision: 9, from: T.defChange, to: null, startMs: 41, endMs: 49, semantic: '激光功率（新窗口）', plateauCheck: true }),
    ];
  }
  return [
    definition(cfg, {
      version: 1,
      revision: 2,
      from: baseFrom,
      to: null,
      semantic: SEMANTICS[cfg.tag] ?? '',
      plateauCheck: cfg.tag === 'cell_temp',
    }),
  ];
}

const GAP_DEFS = [
  { tag: 'laser_power', kind: 'queue_drop', start: T.queueDrop, end: T.queueDrop + 5000, flags: 1 },
  { tag: 'ramp_ratio', kind: 'sequence_gap', start: T.seqGap, end: T.seqGap + 5000, flags: 2 },
  { tag: 'cell_temp', kind: 'acquisition_interrupt', start: T.faultStart, end: T.recover, flags: 4, noSamples: true },
  { tag: 'cell_temp', kind: 'no_samples', start: T.faultStart, end: T.recover, flags: 8, noSamples: true },
  { tag: 'laser_power', kind: 'unknown_definition', start: T.unknownDef, end: T.unknownDef + 5000, flags: 16 },
  { tag: 'laser_power', kind: 'clock_jump', start: T.clockJump, end: T.clockJump + 5000, flags: 32 },
];

function feedbackRows() {
  const row = (worker, key, status, preset, from, to, reason = '', chain = 'none', info = '') => ({
    worker_id: worker,
    measurement_key: key,
    status,
    preset_value: preset,
    stop_reason: reason,
    chain_type: chain,
    target_info: info,
    valid_from_utc: iso(from),
    valid_to_utc: to === null ? null : iso(to),
    observed_at_utc: iso(from),
  });
  const origin = T.dataStart;
  const ad9910 = '127.0.0.1:9 · profile 0';
  return [
    row('w0', 'ramp_ratio', 'running', 0.86, origin, T.w0Pause),
    row('w0', 'ramp_ratio', 'paused', 0.86, T.w0Pause, T.w0TargetChange, '操作员手动暂停'),
    row('w0', 'ramp_ratio', 'running', 0.9, T.w0TargetChange, null),
    row('w1', 'laser_power', 'running', 1.25, origin, T.w1Pause, '', 'ad9910', ad9910),
    row('w1', 'laser_power', 'paused', 1.25, T.w1Pause, T.w1Resume, '等待有效测量', 'ad9910', ad9910),
    row('w1', 'laser_power', 'running', 1.28, T.w1Resume, null, '', 'ad9910', ad9910),
    row('w2', 'cell_temp', 'running', 1.8, origin, T.faultStart),
    row('w2', 'cell_temp', 'paused', 1.8, T.faultStart, T.recover, '设备故障 · 采集中断'),
    row('w2', 'cell_temp', 'running', 1.8, T.recover, null),
    row('w3', 'ramp_ratio', 'paused', 0.8, Date.parse('2026-11-28T00:00:00Z'), null, '等待人工放行'),
  ];
}
const FEEDBACK = feedbackRows();

const DEVICE_EVENTS = [
  { effective_from_utc: iso(T.dataStart), observed_at_utc: iso(T.dataStart), state: 'healthy', source: 'art', generation: 7, message: '', incident_id: '', requires_attention: false, recovery_attempt: 0 },
  { effective_from_utc: iso(T.faultStart), observed_at_utc: iso(T.faultStart + 2000), state: 'stalled', source: 'art', generation: 7, message: '采集静默超过 2.5 s，开始自动重连', incident_id: 'inc-20261130-01', requires_attention: true, recovery_attempt: 0 },
  { effective_from_utc: iso(T.recoveringAt), observed_at_utc: iso(T.recoveringAt + 1000), state: 'recovering', source: 'art', generation: 7, message: '自动重连第 1 次', incident_id: 'inc-20261130-01', requires_attention: true, recovery_attempt: 1 },
  { effective_from_utc: iso(T.recover), observed_at_utc: iso(T.recover + 1000), state: 'healthy', source: 'art', generation: 8, message: '重连成功，恢复采集', incident_id: 'inc-20261130-01', requires_attention: false, recovery_attempt: 1 },
];

/** 生成统计点；raw=true 时固定 5s 原始区间（CSV/选区统计用）；否则按 max_points 合并（merged_count 为合并的原始点数）。 */
function buildPoints(cfg, fromMs, toMs, maxPoints, { raw = false } = {}) {
  const start = Math.max(fromMs, T.dataStart);
  const end = Math.min(toMs, T.dataEnd);
  if (end <= start) return [];
  const span = end - start;
  const gaps = GAP_DEFS.filter((gap) => gap.tag === cfg.tag && gap.end > start && gap.start < end);
  const boundaries = new Set([start, end]);
  const addBoundary = (at) => {
    if (at > start && at < end) boundaries.add(at);
  };
  for (const gap of gaps) {
    addBoundary(gap.start);
    addBoundary(gap.end);
  }
  if (cfg.tag === 'laser_power') {
    addBoundary(T.defChange);
    addBoundary(T.clockJump);
    addBoundary(T.invalidStart);
    addBoundary(T.invalidEnd);
  }
  const sorted = [...boundaries].sort((a, b) => a - b);
  // 特殊边界会把范围切成若干段；每段各自按桶取整，因此为边界预留预算，保证每路 ≤ max_points。
  const bucketMs = raw
    ? 5000
    : Math.max(
        5000,
        Math.ceil(span / Math.max(1, maxPoints - sorted.length + 1) / 5000) * 5000,
      );
  const points = [];
  const pushPoint = (s, e) => {
    const mid = (s + e) / 2;
    if (gaps.some((gap) => gap.noSamples && mid > gap.start && mid < gap.end)) return;
    let flags = 0;
    for (const gap of gaps) {
      if (gap.noSamples) continue;
      if (s >= gap.start && s < gap.end) flags |= gap.flags;
    }
    const values = tagValue(cfg, mid);
    const merged = Math.max(1, Math.round((e - s) / 5000));
    let invalid = 0;
    let quality = {};
    if (cfg.tag === 'laser_power' && s >= T.invalidStart && e <= T.invalidEnd) {
      invalid = 18 * merged;
      quality = { invalid_reasons: { invalid_sample: invalid }, plateau_exceeded: 1 };
    }
    let segment = 'seg-main';
    let version = 1;
    let revision = 1;
    if (cfg.tag === 'laser_power') {
      segment = s >= T.clockJump ? 'seg-clock-2' : 'seg-main';
      version = s >= T.defChange ? 2 : 1;
      revision = version === 2 ? 9 : 4;
    } else if (cfg.tag === 'cell_temp') {
      segment = s >= T.recover ? 'seg-b' : 'seg-a';
      version = 1;
      revision = 2;
    } else if (cfg.tag === 'ramp_ratio') {
      revision = 2;
    }
    points.push({
      start_utc: iso(s),
      end_utc: iso(e),
      mean: round(values.mean),
      std: round(values.sigma),
      min: round(values.min),
      min_at_utc: iso(s + 0.35 * (e - s)),
      max: round(values.max),
      max_at_utc: iso(s + 0.65 * (e - s)),
      valid_count: cfg.valid * merged,
      invalid_count: invalid,
      gap_flags: flags,
      quality,
      session_id: SESSION,
      tag_version: version,
      revision,
      segment_id: segment,
      merged_count: merged,
    });
  };
  for (let index = 0; index < sorted.length - 1; index += 1) {
    const partStart = sorted[index];
    const partEnd = sorted[index + 1];
    if (partEnd - partStart < 1) continue;
    let cursor = partStart;
    while (cursor < partEnd - 0.5) {
      const bucketEnd = Math.min(cursor + bucketMs, partEnd);
      if (bucketEnd > cursor) pushPoint(cursor, bucketEnd);
      cursor = bucketEnd;
    }
  }
  return points;
}

function rangesOverlap(start, end, from, to) {
  if (start === null || start === undefined) return false;
  return start < to && (end === null || end === undefined || end > from);
}

function summarize(fromMs, toMs, tags) {
  const items = tags.map((tag) => {
    const cfg = tagCfg(tag);
    if (!cfg) {
      return { tag, valid_count: 0, invalid_count: 0, point_count: 0, incomplete_count: 0, mean: null, std: null, min: null, min_at_utc: null, max: null, max_at_utc: null, start_utc: null, end_utc: null };
    }
    const raw = buildPoints(cfg, fromMs, toMs, 1200, { raw: true });
    const valid = raw.filter((point) => point.mean !== null && point.valid_count > 0);
    const n = valid.reduce((total, point) => total + point.valid_count, 0);
    const invalidCount = raw.reduce((total, point) => total + point.invalid_count, 0);
    let mean = null;
    let std = null;
    let min = null;
    let minAt = null;
    let max = null;
    let maxAt = null;
    if (n > 0) {
      mean = valid.reduce((total, point) => total + point.valid_count * point.mean, 0) / n;
      const m2 = valid.reduce(
        (total, point) =>
          total + point.valid_count * point.std * point.std + point.valid_count * (point.mean - mean) ** 2,
        0,
      );
      std = Math.sqrt(m2 / n);
      for (const point of valid) {
        if (min === null || point.min < min) {
          min = point.min;
          minAt = point.min_at_utc;
        }
        if (max === null || point.max > max) {
          max = point.max;
          maxAt = point.max_at_utc;
        }
      }
    }
    let first = Infinity;
    let last = -Infinity;
    for (const point of raw) {
      first = Math.min(first, Date.parse(point.start_utc));
      last = Math.max(last, Date.parse(point.end_utc));
    }
    return {
      tag,
      valid_count: n,
      invalid_count: invalidCount,
      point_count: raw.length,
      incomplete_count: raw.filter((point) => point.gap_flags !== 0).length,
      mean: mean === null ? null : round(mean, 9),
      std: std === null ? null : round(std, 9),
      min: min === null ? null : round(min, 9),
      min_at_utc: minAt,
      max: max === null ? null : round(max, 9),
      max_at_utc: maxAt,
      start_utc: raw.length ? iso(first) : null,
      end_utc: raw.length ? iso(last) : null,
    };
  });
  return { ok: true, from: iso(fromMs), to: iso(toMs), items };
}

const CSV_HEADER = 'tag,definition_version,revision,interval_start_utc,interval_end_utc,mean,std,min,min_at_utc,max,max_at_utc,valid_count,invalid_count,gap_flags,quality_json,segment_id,source,device_generation,session_id';
const CSV_HEADER_FIELDS = CSV_HEADER.split(',');
const MAX_EXPORT_ROWS = 200000;

function csvCell(value) {
  if (value === null || value === undefined) return '';
  const text = String(value);
  return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
}

function estimateRawRows(fromMs, toMs, tags) {
  let rows = 0;
  for (const tag of tags) {
    const cfg = tagCfg(tag);
    if (!cfg) continue;
    const start = Math.max(fromMs, T.dataStart);
    const end = Math.min(toMs, T.dataEnd);
    if (end <= start) continue;
    let count = Math.round((end - start) / 5000);
    if (cfg.tag === 'cell_temp') {
      const gapStart = Math.max(start, T.faultStart);
      const gapEnd = Math.min(end, T.recover);
      if (gapEnd > gapStart) count -= Math.round((gapEnd - gapStart) / 5000);
    }
    rows += count;
  }
  return rows;
}

// ---------------------------------------------------------------------------
// 回环静态 + 合成只读 API 服务
// ---------------------------------------------------------------------------
const state = {
  mode: 'empty', // 'empty' | 'normal'
  failMeta: false,
  failItems: false,
  failSeries: false,
  failSummary: false,
};
const log = { requests: [], lastSummary: null, lastCsv: null };

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

function sendJson(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(text),
  });
  res.end(text);
}

function rangeFromUrl(url) {
  const fromRaw = url.searchParams.get('from');
  const toRaw = url.searchParams.get('to');
  if (!fromRaw || !toRaw) return { error: '缺少 from / to 查询参数' };
  const fromMs = Date.parse(fromRaw);
  const toMs = Date.parse(toRaw);
  if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) return { error: 'from / to 不是有效的 ISO 8601 时间' };
  if (fromMs >= toMs) return { error: 'from 必须早于 to' };
  return { fromMs, toMs };
}

function tagsFromUrl(url) {
  const raw = url.searchParams.get('tags');
  if (raw === null || raw === '') return { error: '缺少 tags 查询参数' };
  const tags = raw
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean);
  if (!tags.length) return { error: 'tags 为空' };
  if (tags.length > 64) return { error: 'tags 最多 64 项' };
  return { tags };
}

function buildItems(fromMs, toMs) {
  const start = Math.max(fromMs, T.dataStart);
  const end = Math.min(toMs, T.dataEnd);
  if (end <= start) return [];
  return TAGS.map((cfg) => {
    const versions = [
      ...new Set(
        definitionsFor(cfg)
          .filter((entry) => rangesOverlap(Date.parse(entry.valid_from_utc), entry.valid_to_utc ? Date.parse(entry.valid_to_utc) : null, start, end))
          .map((entry) => entry.version),
      ),
    ].sort((a, b) => a - b);
    let pointCount = Math.round((end - start) / 5000);
    if (cfg.tag === 'cell_temp') {
      const gapStart = Math.max(start, T.faultStart);
      const gapEnd = Math.min(end, T.recover);
      if (gapEnd > gapStart) pointCount -= Math.round((gapEnd - gapStart) / 5000);
    }
    return {
      tag: cfg.tag,
      name: cfg.name,
      unit: cfg.unit,
      feature: cfg.feature,
      first_utc: iso(start),
      last_utc: iso(end),
      point_count: Math.max(0, pointCount),
      versions,
    };
  });
}

function feedbackForRange(fromMs, toMs) {
  // 与 B 的只读查询一致：反馈区间裁剪到 [from, to]，valid_to 非 null。
  return FEEDBACK.filter((entry) =>
    rangesOverlap(
      Date.parse(entry.valid_from_utc),
      entry.valid_to_utc ? Date.parse(entry.valid_to_utc) : null,
      fromMs,
      toMs,
    ),
  )
    .map((entry) => {
      const start = Math.max(Date.parse(entry.valid_from_utc), fromMs);
      const end = Math.min(entry.valid_to_utc ? Date.parse(entry.valid_to_utc) : toMs, toMs);
      return { ...entry, valid_from_utc: iso(start), valid_to_utc: iso(end) };
    })
    .filter((entry) => Date.parse(entry.valid_to_utc) > Date.parse(entry.valid_from_utc))
    .sort(
      (a, b) =>
        a.worker_id.localeCompare(b.worker_id) || Date.parse(a.valid_from_utc) - Date.parse(b.valid_from_utc),
    );
}

/** 与 B 的只读查询一致：含 from 前最近一条基线（effective_from 裁剪到 from），并只返回 [from,to) 内的事件。 */
function deviceEventsForRange(fromMs, toMs) {
  const sorted = [...DEVICE_EVENTS].sort((a, b) => Date.parse(a.effective_from_utc) - Date.parse(b.effective_from_utc));
  const inRange = sorted.filter((event) => {
    const at = Date.parse(event.effective_from_utc);
    return at > fromMs && at < toMs;
  });
  const before = sorted.filter((event) => Date.parse(event.effective_from_utc) <= fromMs);
  const seed = before.length ? [before[before.length - 1]] : [];
  return [...seed, ...inRange].map((event) => ({
    ...event,
    effective_from_utc: iso(Math.max(Date.parse(event.effective_from_utc), fromMs)),
  }));
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  const entry = {
    method: req.method,
    path: url.pathname,
    search: url.search,
    params: Object.fromEntries(url.searchParams.entries()),
    at: Date.now(),
  };
  log.requests.push(entry);

  if (req.method !== 'GET' && req.method !== 'HEAD') {
    sendJson(res, 405, { ok: false, error_code: 'method_not_allowed', message: '只读历史查看器只允许 GET' });
    return;
  }

  // ---- 静态资源：只服务构建产物 ----
  if (req.method === 'GET' && (url.pathname === '/' || url.pathname === '/history.html')) {
    const html = fs.readFileSync(path.join(dist, 'history.html'));
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store', 'Content-Length': html.length });
    res.end(html);
    return;
  }
  if (req.method === 'GET' && url.pathname.startsWith('/assets/')) {
    const name = path.basename(url.pathname);
    const file = path.join(dist, 'assets', name);
    if (!fs.existsSync(file) || !fs.statSync(file).isFile()) {
      sendJson(res, 404, { ok: false, error_code: 'asset_not_found', message: `静态资源不存在：${name}` });
      return;
    }
    const body = fs.readFileSync(file);
    res.writeHead(200, {
      'Content-Type': MIME[path.extname(name)] ?? 'application/octet-stream',
      'Cache-Control': 'no-store',
      'Content-Length': body.length,
    });
    res.end(body);
    return;
  }

  // ---- /api/history/* ----
  if (url.pathname === '/api/history/meta') {
    if (state.failMeta) {
      sendJson(res, 500, { ok: false, error_code: 'meta_failed', message: '历史元数据读取失败（合成故障）' });
      return;
    }
    if (state.mode === 'empty') {
      sendJson(res, 200, {
        ok: true,
        schema_version: 1,
        directory: '/synthetic/history',
        timezone: 'UTC',
        server_time_utc: '2026-12-01T06:00:12Z',
        latest_committed_utc: null,
        months: [],
      });
      return;
    }
    sendJson(res, 200, {
      ok: true,
      schema_version: 1,
      directory: '/synthetic/history',
      timezone: 'UTC',
      server_time_utc: '2026-12-01T06:00:12Z',
      latest_committed_utc: iso(T.latestCommit),
      months: [
        { month: '2026-11', first_utc: '2026-11-01T00:00:00Z', last_utc: '2026-11-30T23:59:59Z', size_bytes: 8123456 },
        { month: '2026-12', first_utc: '2026-12-01T00:00:00Z', last_utc: '2026-12-01T06:00:00Z', size_bytes: 1234567 },
      ],
    });
    return;
  }

  if (url.pathname === '/api/history/items') {
    if (state.failItems) {
      sendJson(res, 500, { ok: false, error_code: 'items_failed', message: '测量项读取失败（合成故障）' });
      return;
    }
    const range = rangeFromUrl(url);
    if (range.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_range', message: range.error });
      return;
    }
    if (state.mode === 'empty') {
      sendJson(res, 200, { ok: true, from: iso(range.fromMs), to: iso(range.toMs), items: [] });
      return;
    }
    sendJson(res, 200, { ok: true, from: iso(range.fromMs), to: iso(range.toMs), items: buildItems(range.fromMs, range.toMs) });
    return;
  }

  if (url.pathname === '/api/history/series') {
    if (state.failSeries) {
      sendJson(res, 500, { ok: false, error_code: 'series_failed', message: '曲线读取失败（合成故障）' });
      return;
    }
    const range = rangeFromUrl(url);
    if (range.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_range', message: range.error });
      return;
    }
    const tagsResult = tagsFromUrl(url);
    if (tagsResult.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_tags', message: tagsResult.error });
      return;
    }
    let maxPoints = Number(url.searchParams.get('max_points') ?? '1200');
    if (!Number.isFinite(maxPoints)) maxPoints = 1200;
    maxPoints = Math.min(5000, Math.max(50, Math.round(maxPoints)));
    const items = [];
    for (const tag of tagsResult.tags) {
      const cfg = tagCfg(tag);
      if (!cfg) continue; // 未知 tag 以空序列返回
      items.push({
        tag: cfg.tag,
        name: cfg.name,
        unit: cfg.unit,
        feature: cfg.feature,
        definitions: definitionsFor(cfg),
        points: buildPoints(cfg, range.fromMs, range.toMs, maxPoints),
        gaps: GAP_DEFS.filter((gap) => gap.tag === cfg.tag && gap.start < range.toMs && gap.end > range.fromMs).map((gap) => ({
          kind: gap.kind,
          start_utc: iso(gap.start),
          end_utc: iso(gap.end),
          observed_at_utc: iso(gap.end),
          details: { synthetic: true },
          tag: cfg.tag,
        })),
      });
    }
    sendJson(res, 200, {
      ok: true,
      from: iso(range.fromMs),
      to: iso(range.toMs),
      max_points: maxPoints,
      latest_committed_utc: iso(T.latestCommit),
      items,
      feedback: feedbackForRange(range.fromMs, range.toMs),
      device_events: deviceEventsForRange(range.fromMs, range.toMs),
    });
    return;
  }

  if (url.pathname === '/api/history/summary') {
    if (state.failSummary) {
      sendJson(res, 500, { ok: false, error_code: 'summary_failed', message: '选区统计失败（合成故障）' });
      return;
    }
    const range = rangeFromUrl(url);
    if (range.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_range', message: range.error });
      return;
    }
    const tagsResult = tagsFromUrl(url);
    if (tagsResult.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_tags', message: tagsResult.error });
      return;
    }
    const body = summarize(range.fromMs, range.toMs, tagsResult.tags);
    log.lastSummary = { ...body, fromParam: url.searchParams.get('from'), toParam: url.searchParams.get('to'), tags: tagsResult.tags };
    sendJson(res, 200, body);
    return;
  }

  if (url.pathname === '/api/history/export.csv') {
    const range = rangeFromUrl(url);
    if (range.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_range', message: range.error });
      return;
    }
    const tagsResult = tagsFromUrl(url);
    if (tagsResult.error) {
      sendJson(res, 400, { ok: false, error_code: 'invalid_tags', message: tagsResult.error });
      return;
    }
    const estimate = estimateRawRows(range.fromMs, range.toMs, tagsResult.tags);
    if (estimate > MAX_EXPORT_ROWS) {
      sendJson(res, 413, {
        ok: false,
        error_code: 'export_too_large',
        message: `导出约 ${estimate.toLocaleString('en-US')} 行，超过 ${MAX_EXPORT_ROWS.toLocaleString('en-US')} 行上限，请缩小时间范围或减少测量项后重试。`,
      });
      return;
    }
    const lines = [CSV_HEADER];
    let rowCount = 0;
    for (const tag of tagsResult.tags) {
      const cfg = tagCfg(tag);
      if (!cfg) continue;
      for (const point of buildPoints(cfg, range.fromMs, range.toMs, 1200, { raw: true })) {
        const fields = [
          tag,
          point.tag_version,
          point.revision,
          point.start_utc,
          point.end_utc,
          point.mean,
          point.std,
          point.min,
          point.min_at_utc,
          point.max,
          point.max_at_utc,
          point.valid_count,
          point.invalid_count,
          point.gap_flags,
          JSON.stringify(point.quality),
          point.segment_id,
          'art',
          point.start_utc >= iso(T.recover) ? 8 : 7,
          point.session_id,
        ];
        lines.push(fields.map(csvCell).join(','));
        rowCount += 1;
      }
    }
    const csv = lines.join('\n') + '\n';
    const stamp = (ms) => new Date(ms).toISOString().slice(0, 16).replace(/[-:T]/g, '');
    const filename = `history_${stamp(range.fromMs)}_${stamp(range.toMs)}.csv`;
    log.lastCsv = { from: range.fromMs, to: range.toMs, tags: tagsResult.tags, rowCount, filename, fromParam: url.searchParams.get('from'), toParam: url.searchParams.get('to') };
    res.writeHead(200, {
      'Content-Type': 'text/csv; charset=utf-8',
      'Content-Disposition': `attachment; filename="${filename}"`,
      'Cache-Control': 'no-store',
      'Content-Length': Buffer.byteLength(csv),
    });
    res.end(csv);
    return;
  }

  sendJson(res, 404, { ok: false, error_code: 'not_found', message: `未找到：${url.pathname}` });
});

await new Promise((resolve, reject) => {
  server.once('error', reject);
  server.listen(0, '127.0.0.1', resolve);
});
const port = server.address().port;
const base = `http://127.0.0.1:${port}`;
console.log('合成服务', base);

const browserPath = findBrowser();
assert.ok(browserPath, '请安装 Edge / Chrome，或通过 SCOPE_BROWSER 指定浏览器可执行文件');
const browser = await chromium.launch({ executablePath: browserPath, headless: true, args: ['--disable-gpu'] });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  locale: 'zh-CN',
  timezoneId: 'Asia/Shanghai',
  acceptDownloads: true,
});
const page = await context.newPage();
page.setDefaultTimeout(7000);

const errors = [];
const expectedConsole = [];
const wsUrls = [];
const browserRequests = [];
let allowHttpErrorConsole = false;
page.on('pageerror', (error) => errors.push('pageerror: ' + (error.stack ?? String(error))));
page.on('console', (msg) => {
  if (msg.type() !== 'error') return;
  const text = msg.text();
  if (allowHttpErrorConsole && /Failed to load resource.*status of (500|413)/.test(text)) {
    expectedConsole.push(text);
    return;
  }
  errors.push('console: ' + text);
});
page.on('websocket', (ws) => wsUrls.push(ws.url()));
page.on('request', (request) => {
  browserRequests.push({ method: request.method(), url: request.url(), type: request.resourceType() });
});

// ---- 页面辅助 ----
const byId = (id) => page.getByTestId(id);
const click = (id) => byId(id).click();
const text = (id) => byId(id).innerText();
const sleep = (ms) => page.waitForTimeout(ms);

async function shot(name, fullPage = true) {
  // position: sticky 的顶栏在 fullPage 截图里会按当前滚动位置绘制；先回到顶部再截，避免伪影。
  if (fullPage) {
    await page.evaluate(() => window.scrollTo(0, 0));
    await sleep(140);
  }
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await page.screenshot({ path: path.join(shots, name + '.png'), fullPage });
}

async function until(predicate, label, timeout = 9000) {
  const deadline = Date.now() + timeout;
  let lastError;
  while (Date.now() < deadline) {
    try {
      if (await predicate()) return;
      lastError = undefined;
    } catch (error) {
      lastError = error;
    }
    await sleep(60);
  }
  throw new Error(`等待超时：${label}${lastError ? '（' + lastError.message + '）' : ''}`);
}

const lastApi = (apiPath) => [...log.requests].reverse().find((request) => request.path === apiPath);

async function viewRange() {
  const el = byId('history-view-range');
  return {
    from: Date.parse(await el.getAttribute('data-from')),
    to: Date.parse(await el.getAttribute('data-to')),
    baseFrom: Date.parse(await el.getAttribute('data-base-from')),
    baseTo: Date.parse(await el.getAttribute('data-base-to')),
  };
}

async function waitView(predicate, label, timeout = 9000) {
  await until(async () => {
    if (!(await byId('history-view-range').count())) return false;
    return predicate(await viewRange());
  }, label, timeout);
  return viewRange();
}

async function chartInfo(tag) {
  return page.evaluate((tagName) => {
    const root = document.querySelector(`[data-testid="history-chart-${tagName}"]`);
    if (!root) return null;
    const canvas = root.querySelector('canvas');
    const rect = canvas.getBoundingClientRect();
    return { ...root.dataset, canvas: { left: rect.left, top: rect.top, width: rect.width, height: rect.height, right: rect.right, bottom: rect.bottom } };
  }, tag);
}

async function scrollToChart(tag) {
  await page.evaluate((tagName) => {
    const root = document.querySelector(`[data-testid="history-chart-${tagName}"]`);
    root?.scrollIntoView({ block: 'center', inline: 'nearest' });
  }, tag);
  await sleep(90);
}

async function chartPoint(tag, atMs) {
  await scrollToChart(tag);
  const info = await chartInfo(tag);
  if (!info) throw new Error(`找不到图表 ${tag}`);
  const left = info.canvas.left + Number(info.plotLeft);
  const right = info.canvas.left + Number(info.plotRight);
  const top = info.canvas.top + Number(info.plotTop);
  const bottom = info.canvas.top + Number(info.plotBottom);
  const view = await viewRange();
  const ratio = (atMs - view.from) / (view.to - view.from);
  return { x: left + ratio * (right - left), y: top + (bottom - top) * 0.58, left, right, top, bottom, info, view };
}

async function hoverChartAt(tag, atMs) {
  const point = await chartPoint(tag, atMs);
  await page.mouse.move(point.x, point.y, { steps: 4 });
  await sleep(140);
  return point;
}

async function cursorTimeOf(tag) {
  const raw = await byId('history-chart-' + tag).getAttribute('data-cursor');
  return raw ? Date.parse(raw) : null;
}

async function waitSeriesSettled(tag = 'laser_power') {
  await byId('history-chart-' + tag).waitFor({ state: 'visible' });
  await until(
    async () =>
      (await byId('history-series-loading').count()) === 0 &&
      (await byId('history-series-initial-loading').count()) === 0,
    'series 加载结束',
  );
}

async function dragSelect(tag, fromMs, toMs) {
  await scrollToChart(tag);
  const startPoint = await chartPoint(tag, fromMs);
  const endPoint = await chartPoint(tag, toMs);
  await page.mouse.move(startPoint.x, startPoint.y);
  await page.mouse.down();
  await page.mouse.move(endPoint.x, endPoint.y, { steps: 14 });
  await page.mouse.up();
  await sleep(160);
}

function parseCsv(content) {
  const rows = [];
  let row = [];
  let field = '';
  let quoted = false;
  for (let index = 0; index < content.length; index += 1) {
    const char = content[index];
    if (quoted) {
      if (char === '"') {
        if (content[index + 1] === '"') {
          field += '"';
          index += 1;
        } else {
          quoted = false;
        }
      } else {
        field += char;
      }
    } else if (char === '"') {
      quoted = true;
    } else if (char === ',') {
      row.push(field);
      field = '';
    } else if (char === '\n') {
      row.push(field);
      rows.push(row);
      row = [];
      field = '';
    } else if (char !== '\r') {
      field += char;
    }
  }
  if (field.length || row.length) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

function firstNumber(value) {
  const match = /-?[\d,]+(?:\.\d+)?/.exec(String(value).replace(/\u00a0/g, ' '));
  assert.ok(match, `无法从 ${JSON.stringify(String(value).slice(0, 120))} 解析数字`);
  return Number(match[0].replace(/,/g, ''));
}

// ---------------------------------------------------------------------------
// 浏览器场景
// ---------------------------------------------------------------------------
async function run() {
  console.log('\n[1] 空历史');
  await page.goto(base + '/history.html', { waitUntil: 'domcontentloaded' });
  await byId('history-empty').waitFor();
  checkIncludes(await text('history-empty'), '尚无已提交的历史数据', '空历史显示明确空态');
  checkIncludes(await text('history-readonly'), '只读', '页眉显示只读标识');
  checkIncludes(await text('history-readonly-note'), '不访问实时示波器、设备或反馈', '只读说明声明不访问实时服务');
  checkEqual((await text('history-last-commit-value')).trim(), '—', '空历史时最后提交时间为横线，不伪装数据');
  const tzText = await text('history-timezone');
  checkIncludes(tzText, 'Asia/Shanghai', '显示浏览器时区名称');
  checkIncludes(tzText, 'UTC+08:00', '显示 UTC 偏移');
  checkEqual((await byId('history-chart-laser_power').count()), 0, '空历史不渲染任何图表');
  checkEqual((await byId('history-summary-panel').count()), 0, '空历史不渲染选区/统计面板');
  await shot('01-empty');
  const metaBefore = log.requests.filter((request) => request.path === '/api/history/meta').length;
  await click('history-empty-refresh');
  await until(() => log.requests.filter((request) => request.path === '/api/history/meta').length > metaBefore, '空态刷新重新读取 meta');
  check(true, '空态“刷新”重新读取 meta（不请求强制提交）');
  checkEqual(
    log.requests.filter((request) => request.path.startsWith('/api/')).every((request) => request.path === '/api/history/meta'),
    true,
    '空历史仅请求 meta，不请求 items/series/实时接口',
  );

  state.mode = 'normal';
  await click('history-empty-refresh');
  await waitSeriesSettled('laser_power');
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 3, '默认自动选择 3 路并渲染 3 图');

  console.log('\n[2] 默认 24h 多图 / 跨月 / 目标 / 故障 / 缺口');
  checkIncludes(await text('history-last-commit-value'), '2026-12-01 14:00:00', '最后提交时间按显示时区展示（UTC 06:00 → 本地 14:00）');
  checkIncludes(await text('history-last-commit'), 'UTC', '最后提交同时给出 UTC 时间');
  checkIncludes(await text('history-range-label'), '2026-11-30 14:00:00', '默认 24h 范围起点按本地时区显示（跨月）');
  checkIncludes(await text('history-range-label'), '2026-12-01 14:00:00', '默认 24h 范围终点为最后提交时间');
  checkIncludes(await text('history-query'), '2026-11、2026-12', '展示可用历史库月份（跨月）');
  checkEqual((await text('history-selection-count')).replace(/\s+/g, ' ').trim(), '已选 3 / 可选 4', 'items 自动选中前 3 路，共 4 路可选');
  let view = await viewRange();
  checkEqual(view.from, Date.parse('2026-11-30T06:00:00Z'), '默认视图起点 = 最后提交前 24h（UTC）');
  checkEqual(view.to, Date.parse('2026-12-01T06:00:00Z'), '默认视图终点 = 最后提交时间');
  const itemsReq = lastApi('/api/history/items');
  const seriesReq = lastApi('/api/history/series');
  checkIncludes(itemsReq.params.from, '2026-11-30T06:00:00Z', 'items 请求使用本地时间换算后的 UTC from');
  checkIncludes(itemsReq.params.to, '2026-12-01T06:00:00Z', 'items 请求使用 UTC to');
  checkEqual(seriesReq.params.tags, 'laser_power,ramp_ratio,cell_temp', 'series 请求 tags 为所选 3 路');
  checkEqual(seriesReq.params.max_points, '1200', 'series 请求每路 max_points=1200');
  checkEqual(seriesReq.method, 'GET', 'series 为只读 GET');

  const laser = await chartInfo('laser_power');
  const ratio = await chartInfo('ramp_ratio');
  const temp = await chartInfo('cell_temp');
  check(Number(laser.points) > 0 && Number(laser.visiblePoints) > 0, '激光功率图有已提交统计点');
  check(Number(laser.runs) >= 4, `激光功率在缺口/定义/分段处断线（runs=${laser.runs}）`);
  checkEqual(laser.targets, '3', '激光功率显示按 Worker 分段的 3 段设定值目标线（w1）');
  checkEqual(laser.faults, '2', '激光功率图记录 2 个设备故障标记（stalled / recovering）');
  checkEqual(laser.recoveries, '1', '激光功率图记录 1 个恢复标记（healthy）');
  checkEqual(laser.gaps, '3', '激光功率返回 queue_drop / unknown_definition / clock_jump 三条缺口记录');
  checkEqual(laser.boundaries, '2', '激光功率在定义变化与分段变化处有边界标记');
  checkIncludes(laser.gapHint, '队列丢弃', '激光功率缺口提示包含队列丢弃');
  checkEqual(ratio.targets, '4', 'RAMP 比值显示两个 Worker 共 4 段目标线（w0 三段 + w3 一段）');
  checkEqual(ratio.runs, '3', 'RAMP 比值在 sequence_gap 处断线为 3 段');
  checkEqual(temp.runs, '2', '气室温度在采集中断前后断为 2 段，不跨缺口连线');
  checkEqual(temp.gaps, '2', '气室温度返回采集中断与无样本两条缺口记录');
  checkEqual(temp.gapGroups, '1', '同一区间的采集中断 + 无样本在图上合并为一条图带');
  checkEqual(temp.targets, '3', '气室温度显示 w2 的 3 段目标线（运行/故障暂停/恢复）');
  check(Number(laser.merged) > 0, '24h 长范围由服务端合并显示（merged_count>1）');
  check(Number(temp.boundaries) >= 1, '气室温度在恢复/分段变化处有边界标记');
  checkEqual(laser.tag, 'laser_power', '图表根节点暴露稳定 data-tag');

  const canvasStats = await page.evaluate(() => {
    const out = {};
    for (const tag of ['laser_power', 'ramp_ratio', 'cell_temp']) {
      const root = document.querySelector(`[data-testid="history-chart-${tag}"]`);
      const canvas = root?.querySelector('canvas');
      if (!canvas) {
        out[tag] = null;
        continue;
      }
      const ctx = canvas.getContext('2d');
      const image = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      let nonBg = 0;
      const colors = new Set();
      for (let index = 0; index < image.length; index += 4 * 11) {
        const r = image[index];
        const g = image[index + 1];
        const b = image[index + 2];
        const a = image[index + 3];
        if (a === 0) continue;
        if (Math.abs(r - 242) + Math.abs(g - 241) + Math.abs(b - 236) > 24) nonBg += 1;
        colors.add(`${r >> 4},${g >> 4},${b >> 4},${a >> 4}`);
      }
      out[tag] = { nonBg, colors: colors.size, width: canvas.width, height: canvas.height };
    }
    return out;
  });
  for (const tag of ['laser_power', 'ramp_ratio', 'cell_temp']) {
    check(canvasStats[tag] && canvasStats[tag].nonBg > 300 && canvasStats[tag].colors >= 8, `${tag} 画布绘制了网格/曲线/包络/目标/标记（非背景像素 ${canvasStats[tag]?.nonBg}，颜色 ${canvasStats[tag]?.colors}）`);
  }
  const eventsText = await text('history-events-panel');
  checkIncludes(eventsText, '操作员手动暂停', '事件面板显示暂停原因（操作员手动暂停）');
  checkIncludes(eventsText, '等待人工放行', '事件面板显示 w3 暂停原因（等待人工放行）');
  checkIncludes(eventsText, '设备故障 · 采集中断', '事件面板显示 w2 因设备故障暂停的原因');
  checkIncludes(eventsText, '等待有效测量', '事件面板显示 w1 暂停原因（等待有效测量）');
  checkIncludes(eventsText, '自动重连第 1 次', '事件面板显示设备恢复尝试');
  checkEqual(await page.locator('[data-testid^="history-feedback-w3-"]').count(), 1, 'w3 在范围开始前生效的反馈区间仍被返回并展示');
  checkEqual(
    await page.locator('[data-testid^="history-device-event-"][data-fault="true"]').count(),
    2,
    '事件面板列出 2 条故障类设备事件（stalled / recovering）',
  );
  for (const kind of ['queue_drop', 'sequence_gap', 'acquisition_interrupt', 'no_samples', 'unknown_definition', 'clock_jump']) {
    const legend = byId('gap-legend-' + kind);
    checkEqual(await legend.getAttribute('data-count'), '1', `缺口图例 ${kind} 计数为 1（不重复计数）`);
  }
  await shot('02-overview');

  console.log('\n[3] 悬停游标 / 固定游标 / 生效定义 / Ratio 来源 / 缺口缺数');
  const targetAtFault = Date.parse('2026-11-30T09:05:00Z');
  await hoverChartAt('laser_power', targetAtFault);
  await byId('history-cursor-time').waitFor();
  const hoverCursor = await cursorTimeOf('laser_power');
  check(hoverCursor !== null && Math.abs(hoverCursor - targetAtFault) < 4 * 60e3, `悬停换算到目标时刻附近（游标 ${new Date(hoverCursor ?? 0).toISOString()}）`);
  checkIncludes(await text('history-cursor-time'), '2026-11-30 17:', '悬停游标按显示时区展示日期时间（09:05Z → 本地 17:05）');
  checkIncludes(await page.locator('.h-cursor-time').innerText(), 'UTC', '游标读数同时给出 UTC 时间');
  checkEqual(await byId('history-cursor-row-laser_power').getAttribute('data-found'), 'true', '悬停时刻激光功率有统计点');
  check(
    (await byId('history-cursor-mean-laser_power').innerText()).match(/\d\.\d+/) !== null,
    '悬停读数显示激光功率均值数值',
  );
  const cursorFb = await text('history-cursor-feedback-laser_power');
  checkIncludes(cursorFb, 'w1', '游标读数显示激光功率的反馈 Worker w1');
  checkIncludes(cursorFb, '运行中', '游标时刻 w1 状态为运行中');
  checkIncludes(cursorFb, '目标 1.250 V', '游标时刻 w1 设定值目标为 1.25 V');
  checkEqual(await byId('history-definition-laser_power').getAttribute('data-version'), '1', '01:00Z 游标显示旧定义 v1');
  checkEqual(await byId('history-definition-laser_power').getAttribute('data-session'), 'sess-a7f3c9', '定义身份包含 session_id');
  let defWindow = await text('history-def-window-laser_power');
  checkIncludes(defWindow, 'CH6', '定义面板显示标量通道（channel 5 → CH6）');
  checkIncludes(defWindow, '31.0–39.0 ms', '定义面板显示窗口 31–39 ms');
  checkIncludes(await text('history-def-version-laser_power'), 'v1', '定义面板显示版本 v1');
  checkIncludes(await text('history-def-valid-laser_power'), '2026-12-01 10:00:00', '定义面板显示旧版本有效区间终点（本地 10:00）');
  checkIncludes(await text('history-cursor-device'), '恢复中', '01:00Z 游标显示设备恢复中');
  checkIncludes(await text('history-cursor-device'), '重连 1 次', '设备读数显示重连次数');
  await hoverChartAt('ramp_ratio', targetAtFault);
  checkEqual(await byId('history-cursor-row-ramp_ratio').getAttribute('data-found'), 'true', '悬停时刻 RAMP 比值有统计点');
  const ratioCursorFb = await text('history-cursor-feedback-ramp_ratio');
  checkIncludes(ratioCursorFb, 'w0', 'RAMP 比值游标显示 w0');
  checkIncludes(ratioCursorFb, '目标 0.860', 'RAMP 比值游标显示 w0 目标 0.86');
  checkIncludes(ratioCursorFb, 'w3', 'RAMP 比值游标显示共用该测量的 w3');
  checkIncludes(ratioCursorFb, '等待人工放行', 'RAMP 比值游标显示 w3 暂停原因');
  checkEqual(await byId('history-definition-ramp_ratio').getAttribute('data-version'), '1', 'RAMP 比值定义版本为 v1');
  const ratioDef = await text('history-def-ratio-ramp_ratio');
  checkIncludes(ratioDef, 'laser_power', 'Ratio 来源显示分子标签');
  checkIncludes(ratioDef, 'cell_temp', 'Ratio 来源显示分母标签');
  checkIncludes(ratioDef, '激光功率', 'Ratio 来源解析出分子名称');
  checkIncludes(ratioDef, '气室温度', 'Ratio 来源解析出分母名称');

  await hoverChartAt('cell_temp', targetAtFault);
  checkEqual(await byId('history-cursor-row-cell_temp').getAttribute('data-found'), 'false', '气室温度在采集中断区间没有统计点');
  checkIncludes(await text('history-cursor-missing-cell_temp'), '不以上一读数填充', '缺数游标明确提示不以上一读数填充');
  checkIncludes(await text('history-cursor-device'), '恢复中', '01:05Z 设备处于恢复中');
  checkIncludes(await text('history-cursor-feedback-cell_temp'), '设备故障 · 采集中断', '气室温度游标显示暂停原因（设备故障）');
  checkEqual(await byId('history-cursor-row-laser_power').getAttribute('data-found'), 'true', '同一游标时刻激光功率仍显示统计点');
  await shot('03-cursor', false);

  await hoverChartAt('laser_power', Date.parse('2026-12-01T02:20:00Z'));
  checkEqual(await byId('history-definition-laser_power').getAttribute('data-version'), '2', '02:20Z 游标切换到新定义 v2');
  defWindow = await text('history-def-window-laser_power');
  checkIncludes(defWindow, '41.0–49.0 ms', 'v2 定义窗口为 41–49 ms（不套用旧定义）');
  checkIncludes(await text('history-def-valid-laser_power'), '2026-12-01 10:00:00', 'v2 有效区间起点为本地 10:00（02:00Z）');
  checkIncludes(await text('history-def-valid-laser_power'), '至今', 'v2 有效区间未关闭（至今）');
  checkEqual(await page.locator('[data-testid="history-def-version-chip-laser_power-0"]').count(), 1, '定义面板列出视图内旧版本 v1');
  checkEqual(await page.locator('[data-testid="history-def-version-chip-laser_power-1"]').count(), 1, '定义面板列出视图内新版本 v2');
  checkIncludes(await text('history-def-version-chip-laser_power-0'), 'v1', '版本列表包含 v1 及其区间');
  checkIncludes(await text('history-def-version-chip-laser_power-1'), 'v2', '版本列表包含 v2 及其区间');
  checkEqual(
    await page.locator('[data-testid="history-def-versions-laser_power"] .h-def-version-chip.is-active').count(),
    1,
    '版本列表中只有一个当前生效版本高亮',
  );
  checkIncludes(
    await page.locator('[data-testid="history-def-versions-laser_power"] .h-def-version-chip.is-active').innerText(),
    'v2',
    '高亮的是 v2 而非最新固定值',
  );

  // 固定游标：鼠标移开后仍保留同一时刻。
  const pinPoint = await chartPoint('laser_power', Date.parse('2026-12-01T02:20:00Z'));
  await page.mouse.click(pinPoint.x, pinPoint.y);
  await sleep(150);
  await byId('history-pinned-badge').waitFor();
  const pinnedText = await text('history-cursor-time');
  checkEqual(await byId('history-cursor-row-laser_power').getAttribute('data-found'), 'true', '单击固定游标后读数保持');
  await page.mouse.move(6, 6);
  await sleep(160);
  checkEqual(await text('history-cursor-time'), pinnedText, '鼠标移开图表后固定游标时间不变');
  checkEqual(await byId('history-definition-laser_power').getAttribute('data-version'), '2', '固定游标保持 v2 定义读数');
  checkEqual(await byId('history-cursor-future').count(), 0, '已提交时刻不显示“晚于最后提交”警告');
  await page.keyboard.press('Escape');
  await until(async () => (await byId('history-pinned-badge').count()) === 0, 'Esc 解除固定');
  checkEqual((await byId('history-cursor-empty').count()), 1, 'Esc 解除固定后游标读数回到空提示');

  // 键盘：方向键移动固定游标、= 放大、0 重置。
  await page.evaluate(() => document.querySelector('[data-testid="history-chart-laser_power"]')?.focus());
  await page.keyboard.press('ArrowRight');
  await byId('history-pinned-badge').waitFor();
  const kbTime1 = await text('history-cursor-time');
  checkIncludes(kbTime1, '2026-12-01 02:', '键盘 ArrowRight 以视图中心为起点固定游标并移到下一统计边界');
  await page.keyboard.press('ArrowRight');
  await until(async () => (await text('history-cursor-time')) !== kbTime1, '键盘再次 ArrowRight 移动游标');
  check(true, '键盘 ArrowRight 移动到下一统计边界并保持固定');
  await page.keyboard.press('=');
  await waitView((candidate) => candidate.to - candidate.from < (candidate.baseTo - candidate.baseFrom) * 0.8, '键盘 = 放大');
  check(true, '键盘 = 放大共享视野');
  await page.keyboard.press('0');
  await waitView((candidate) => candidate.from === candidate.baseFrom && candidate.to === candidate.baseTo, '键盘 0 重置视野');
  check(true, '键盘 0 重置视野');
  await page.keyboard.press('Escape');
  await until(async () => (await byId('history-pinned-badge').count()) === 0, 'Esc 取消键盘游标');
  await waitSeriesSettled('laser_power');

  console.log('\n[4] 共享缩放 / 平移 / 重置 / 放大后原始点');
  view = await viewRange();
  const baseSpan = view.to - view.from;
  const seriesCountBefore = log.requests.filter((request) => request.path === '/api/history/series').length;
  await click('history-zoom-in');
  await waitView((candidate) => candidate.to - candidate.from < baseSpan - 1000, '按钮放大视图');
  await waitSeriesSettled('laser_power');
  await until(() => log.requests.filter((request) => request.path === '/api/history/series').length > seriesCountBefore, '放大后重新读取 series');
  await until(async () => {
    const candidate = await viewRange();
    const request = lastApi('/api/history/series');
    return Date.parse(request.params.from) === candidate.from && Date.parse(request.params.to) === candidate.to;
  }, '放大后 series 请求范围与视图一致');
  check(true, '放大后按新视图范围重新读取 series（from/to 与视图一致）');
  check(await byId('history-zoomed-badge').isVisible(), '放大后显示“已缩放”提示');
  check(await byId('history-reset-view').isEnabled(), '放大后“重置视野”可用');
  const zoomed1 = await viewRange();
  check(zoomed1.from >= zoomed1.baseFrom && zoomed1.to <= zoomed1.baseTo, '放大视图不超出查询范围');

  const wheelPoint = await chartPoint('ramp_ratio', (zoomed1.from + zoomed1.to) / 2);
  await page.mouse.move(wheelPoint.x, wheelPoint.y);
  await page.mouse.wheel(0, -300);
  await waitView((candidate) => candidate.to - candidate.from < zoomed1.to - zoomed1.from - 1000, '滚轮放大');
  await waitSeriesSettled('laser_power');
  await until(async () => {
    const candidate = await viewRange();
    const request = lastApi('/api/history/series');
    return Date.parse(request.params.from) === candidate.from && Date.parse(request.params.to) === candidate.to;
  }, '滚轮放大后 series 请求与视图一致');
  check(true, '滚轮在指针位置放大（共享 x 轴）并重新读取对应范围');
  check((await byId('history-zoomed-badge').isVisible()), '滚轮放大后仍标记已缩放');

  const beforePan = await viewRange();
  await click('history-pan-right');
  await waitView((candidate) => candidate.from > beforePan.from + 100, '右移视图');
  await waitSeriesSettled('laser_power');
  const afterPan = await viewRange();
  check(afterPan.to - afterPan.from === beforePan.to - beforePan.from, '平移保持视图跨度不变');
  check(afterPan.to <= afterPan.baseTo && afterPan.from >= afterPan.baseFrom, '平移不越出查询范围');
  await click('history-pan-left');
  await waitView((candidate) => Math.abs(candidate.from - beforePan.from) <= 1000, '左移回到原视图');
  await waitSeriesSettled('laser_power');
  check(true, '左移平移回到原视图');

  await click('history-reset-view');
  await waitView((candidate) => candidate.from === candidate.baseFrom && candidate.to === candidate.baseTo, '重置视野');
  await waitSeriesSettled('laser_power');
  checkEqual(await byId('history-zoomed-badge').count(), 0, '重置后取消“已缩放”提示');
  check(await byId('history-reset-view').isDisabled(), '重置后“重置视野”禁用');

  // 连续放大直到原始统计点（merged_count 全部为 1）。
  for (let index = 0; index < 12; index += 1) {
    await click('history-zoom-in');
    await sleep(45);
  }
  await until(async () => {
    const candidate = await viewRange();
    if (candidate.to - candidate.from > 15 * 60e3) return false;
    const info = await chartInfo('laser_power');
    return Boolean(info) && Number(info.merged) === 0 && Number(info.visiblePoints) > 0 && (await byId('history-series-loading').count()) === 0;
  }, '放大到原始 5s 统计点', 12000);
  const rawInfo = await chartInfo('laser_power');
  checkIncludes(rawInfo.merged, '0', '放大到足够小后不再合并（merged_count=1 的原始统计点）');
  check(Number(rawInfo.points) > 0 && Number(rawInfo.visiblePoints) > 0, '原始统计点视图有可见点');
  const rawRange = await viewRange();
  check(rawRange.to - rawRange.from <= 15 * 60e3, `连续放大后视图跨度 ${Math.round((rawRange.to - rawRange.from) / 1000)} s`);
  await shot('05-zoomed');
  await click('history-reset-view');
  await waitView((candidate) => candidate.from === candidate.baseFrom && candidate.to === candidate.baseTo, '回到 24h 基准视图');
  await waitSeriesSettled('laser_power');

  console.log('\n[5] 拖拽选区 → summary → 涉及定义 → CSV 下载');
  const selFrom = Date.parse('2026-11-30T20:00:00Z');
  const selTo = Date.parse('2026-11-30T22:10:00Z'); // 包含 22:00–22:02 的无效样本区间
  const summaryCountBefore = log.requests.filter((request) => request.path === '/api/history/summary').length;
  await dragSelect('laser_power', selFrom, selTo);
  await until(
    async () =>
      log.requests.filter((request) => request.path === '/api/history/summary').length > summaryCountBefore &&
      (await byId('history-summary-loading').count()) === 0,
    '拖拽选区触发 summary 并返回',
  );
  await byId('history-selection-range').waitFor();
  checkEqual(log.lastSummary.tags.join(','), 'laser_power,ramp_ratio,cell_temp', 'summary 请求携带全部所选 3 路');
  checkEqual(log.lastSummary.fromParam, lastApi('/api/history/summary').params.from, 'summary from 参数为 UTC ISO');
  checkEqual(log.lastSummary.toParam, lastApi('/api/history/summary').params.to, 'summary to 参数为 UTC ISO');
  const summaryFrom = Date.parse(log.lastSummary.fromParam);
  const summaryTo = Date.parse(log.lastSummary.toParam);
  check(summaryFrom >= Date.parse('2026-11-30T19:58:00Z') && summaryTo <= Date.parse('2026-11-30T22:12:00Z'), '拖拽选区落在请求的两个时间点附近（像素→时间映射）');
  check(summaryTo - summaryFrom > 10 * 60e3, '拖拽选区覆盖足够跨度（>10 分钟）');
  const summaryText = await text('history-summary-panel');
  checkIncludes(summaryText, '总体标准差', '选区面板明确标注总体标准差');
  const localFrom = await page.evaluate((isoText) => {
    const d = new Date(isoText);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }, log.lastSummary.fromParam);
  checkIncludes(await text('history-selection-range'), localFrom, '选区范围按显示时区展示（与 summary from 一致）');
  const expectedLaser = log.lastSummary.items.find((item) => item.tag === 'laser_power');
  check(expectedLaser && expectedLaser.mean !== null && expectedLaser.invalid_count > 0, '合成 summary：laser_power 含无效样本且可计算均值');
  checkEqual(await byId('history-summary-item-laser_power').getAttribute('data-has-data'), 'true', 'laser_power 选区统计有数据');
  const meanShown = firstNumber(await text('summary-mean-laser_power'));
  const stdShown = firstNumber(await text('summary-std-laser_power'));
  check(Math.abs(meanShown - expectedLaser.mean) <= Math.max(0.0005, Math.abs(expectedLaser.mean) * 0.001), `选区均值与 summary 响应一致（显示 ${meanShown} / 响应 ${expectedLaser.mean}）`);
  check(Math.abs(stdShown - expectedLaser.std) <= Math.max(0.0005, Math.abs(expectedLaser.std) * 0.002), `选区总体标准差与 summary 响应一致（显示 ${stdShown} / 响应 ${expectedLaser.std}）`);
  const countsText = (await text('summary-counts-laser_power')).replace(/\s+/g, ' ');
  checkIncludes(countsText, new Intl.NumberFormat('zh-CN').format(expectedLaser.valid_count), '有效样本计数与 summary 响应一致');
  checkIncludes(countsText, new Intl.NumberFormat('zh-CN').format(expectedLaser.invalid_count), '无效样本计数与 summary 响应一致');
  checkIncludes(await text('history-summary-item-laser_power'), '不完整', '展示不完整区间计数');
  checkIncludes(await text('history-summary-item-laser_power'), '最小值', '展示极值');
  checkIncludes(await text('history-summary-item-laser_power'), '最大值', '展示极值');
  checkIncludes(await text('history-summary-def-laser_power'), 'v1', '选区涉及定义按交集列出 laser_power v1');
  checkEqual(await page.locator('[data-testid="history-summary-def-chip-laser_power-0"]').count(), 1, '选区涉及定义忽略区间外的 v2');
  checkIncludes(await text('history-summary-def-ramp_ratio'), 'v1', '选区涉及定义列出 ramp_ratio v1');
  checkIncludes(await text('history-summary-panel'), '选区统计不跨定义语义', '提示选区统计不跨定义语义解释');
  await shot('04-selection');

  const csvLink = byId('history-csv');
  const csvHref = await csvLink.getAttribute('href');
  const csvUrl = new URL(csvHref, base);
  checkEqual(csvUrl.pathname, '/api/history/export.csv', 'CSV 链接指向只读 export.csv');
  checkEqual(csvUrl.searchParams.get('from'), log.lastSummary.fromParam, '有选区时 CSV 导出范围为选区 from');
  checkEqual(csvUrl.searchParams.get('to'), log.lastSummary.toParam, '有选区时 CSV 导出范围为选区 to');
  checkEqual(csvUrl.searchParams.get('tags'), 'laser_power,ramp_ratio,cell_temp', 'CSV 导出范围为所选 3 路');
  check(await csvLink.getAttribute('download') !== null, 'CSV 链接带 download 文件名提示');
  const downloadPromise = page.waitForEvent('download', { timeout: 15000 });
  await csvLink.scrollIntoViewIfNeeded();
  await csvLink.click();
  const download = await downloadPromise;
  const downloadPath = await download.path();
  const csvContent = fs.readFileSync(downloadPath, 'utf8');
  check(/^history_.*\.csv$/.test(download.suggestedFilename()), `CSV 下载文件名合理（${download.suggestedFilename()}）`);
  check(log.lastCsv && log.lastCsv.rowCount > 1000, `CSV 导出原始统计点（${log.lastCsv?.rowCount} 行）`);
  const csvRows = parseCsv(csvContent);
  checkEqual(csvRows[0].join(','), CSV_HEADER, 'CSV 表头与契约固定列完全一致');
  checkEqual(csvRows[0].length, CSV_HEADER_FIELDS.length, 'CSV 表头 19 列');
  checkEqual(csvRows.length, log.lastCsv.rowCount + 1, 'CSV 行数 = 服务端原始统计行数 + 表头');
  const badRow = csvRows.slice(1).find((row) => row.length !== CSV_HEADER_FIELDS.length);
  checkEqual(badRow, undefined, 'CSV 每行 19 列（含转义的 quality_json）');
  check(!/NaN|Infinity/.test(csvContent), 'CSV 不含 NaN/Infinity');
  checkIncludes(csvContent, 'laser_power,', 'CSV 包含 laser_power 原始行');
  const parsedQuality = csvRows.slice(1).map((row) => {
    try {
      return JSON.parse(row[14]);
    } catch {
      return null;
    }
  });
  check(parsedQuality.every((quality) => quality !== null && typeof quality === 'object'), 'CSV 的 quality_json 均为可解析 JSON');
  check(csvRows.slice(1).some((row) => Number(row[12]) > 0), 'CSV 包含无效样本计数（invalid_count>0）');
  checkEqual(Date.parse(log.lastCsv.fromParam), summaryFrom, 'CSV 请求 from 与选区一致');
  checkEqual(Date.parse(log.lastCsv.toParam), summaryTo, 'CSV 请求 to 与选区一致');
  check(log.lastCsv.tags.join(',') === 'laser_power,ramp_ratio,cell_temp', 'CSV 请求 tags 与所选一致');

  await click('history-selection-clear');
  await byId('history-summary-empty').waitFor();
  checkEqual(await byId('history-selection-range').count(), 0, '清除选区后 summary 结果清空');
  const csvHrefBase = await byId('history-csv').getAttribute('href');
  const csvBaseUrl = new URL(csvHrefBase, base);
  view = await viewRange();
  checkEqual(Date.parse(csvBaseUrl.searchParams.get('from')), view.baseFrom, '无选区时 CSV 回退到当前查询范围 from');
  checkEqual(Date.parse(csvBaseUrl.searchParams.get('to')), view.baseTo, '无选区时 CSV 回退到当前查询范围 to');
  checkIncludes(await byId('history-csv').innerText(), '当前查询范围', '无选区时导出按钮标明当前查询范围');

  console.log('\n[6] 键盘选区（游标起点 → ArrowRight → 终点）');
  const kbStartPoint = await chartPoint('laser_power', Date.parse('2026-12-01T00:30:00Z'));
  await page.mouse.click(kbStartPoint.x, kbStartPoint.y);
  await sleep(140);
  await click('selection-start');
  await byId('history-anchor-note').waitFor();
  checkIncludes(await text('history-anchor-note'), '选区起点', '“以游标为选区起点”设置起点并提示');
  const kbCursorBefore = await text('history-cursor-time');
  await page.keyboard.press('ArrowRight');
  await until(async () => (await text('history-cursor-time')) !== kbCursorBefore, 'ArrowRight 移动固定游标到下一统计边界');
  const kbCursorMid = await text('history-cursor-time');
  await page.keyboard.press('ArrowRight');
  await until(async () => (await text('history-cursor-time')) !== kbCursorMid, '再次 ArrowRight 移动固定游标');
  check(true, '键盘 ArrowRight 连续移动固定游标到统计边界（选区跨度 > 1 秒）');
  await click('selection-end');
  await until(async () => (await byId('history-selection-range').count()) === 1 && (await byId('history-summary-loading').count()) === 0, '键盘选区调用 summary');
  checkEqual((await byId('history-summary-item-laser_power').count()), 1, '键盘选区同样生成统计结果');
  const kbFrom = Date.parse(log.lastSummary.fromParam);
  const kbTo = Date.parse(log.lastSummary.toParam);
  check(kbFrom >= Date.parse('2026-12-01T00:28:00Z') && kbFrom <= Date.parse('2026-12-01T00:31:00Z'), '键盘选区起点来自固定游标时刻');
  check(kbTo > kbFrom, '键盘选区终点晚于起点（ArrowRight 移动了游标）');
  await click('history-selection-clear');
  await byId('history-summary-empty').waitFor();
  await page.mouse.move(8, 8);
  await page.keyboard.press('Escape');
  await until(async () => (await byId('history-pinned-badge').count()) === 0, '清除键盘游标固定');

  console.log('\n[7] 测量多选 / 全选 / 清空 / 搜索筛选');
  await page.evaluate(() => window.scrollTo(0, 0));
  await byId('history-item-detuning').check();
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 4, '增加第 4 路后渲染 4 图');
  await waitSeriesSettled('detuning');
  checkIncludes(lastApi('/api/history/series').params.tags, 'detuning', '多选后 series 请求包含 detuning');
  checkEqual((await text('history-selection-count')).replace(/\s+/g, ' ').trim(), '已选 4 / 可选 4', '多选计数更新为 4 / 4');
  const detuningInfo = await chartInfo('detuning');
  checkEqual(detuningInfo.targets, '0', '无反馈订阅的 detuning 不绘制目标线');
  checkEqual(detuningInfo.runs, '1', 'detuning 连续区间连为一段');
  await byId('history-item-detuning').uncheck();
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 3, '取消 detuning 后剩 3 图');
  await waitSeriesSettled('laser_power');
  check(!lastApi('/api/history/series').params.tags.includes('detuning'), '取消勾选后 series 请求不再包含 detuning');

  await byId('history-item-search').fill('温度');
  await until(async () => (await page.locator('[data-testid^="history-item-row-"]').count()) === 1, '搜索筛选测量项');
  checkIncludes(await text('history-item-row-cell_temp'), '气室温度', '筛选“温度”只剩气室温度');
  await click('history-clear-tags');
  await byId('history-no-selection').waitFor();
  checkEqual(await page.locator('[data-testid^="history-chart-"]').count(), 0, '清空选择后不显示图表');
  checkEqual(await byId('history-csv').count(), 0, '清空选择后不提供 CSV 链接');
  await click('history-select-all');
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 1, '筛选态全选只选筛选结果');
  await waitSeriesSettled('cell_temp');
  checkEqual(lastApi('/api/history/series').params.tags, 'cell_temp', '筛选态全选只选择可见的 cell_temp');
  await byId('history-item-search').fill('');
  await until(async () => (await page.locator('[data-testid^="history-item-row-"]').count()) === 4, '清空搜索后显示全部 4 路');
  await click('history-select-all');
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 4, '清空搜索后全选 4 路');
  await waitSeriesSettled('detuning');
  await byId('history-item-detuning').uncheck();
  await until(async () => (await page.locator('[data-testid^="history-chart-"]').count()) === 3, '恢复 3 路选择');
  await waitSeriesSettled('laser_power');
  checkEqual((await text('history-selection-count')).replace(/\s+/g, ' ').trim(), '已选 3 / 可选 4', '恢复默认 3 路选择');

  console.log('\n[8] 自定义跨月范围 / 最后提交之后不可见 / 无效范围');
  await page.evaluate(() => window.scrollTo(0, 0));
  await byId('history-from').fill('2026-11-25T08:00:00');
  await byId('history-to').fill('2026-12-01T15:30:00');
  await click('history-apply-range');
  await until(() => {
    const request = lastApi('/api/history/series');
    return request && request.params.from === '2026-11-25T00:00:00Z' && request.params.to === '2026-12-01T07:30:00Z';
  }, '自定义范围触发 series 请求（跨月）');
  await waitSeriesSettled('laser_power');
  view = await viewRange();
  checkEqual(view.baseFrom, Date.parse('2026-11-25T00:00:00Z'), '自定义范围 from 按本地时间换算为 UTC');
  checkEqual(view.baseTo, Date.parse('2026-12-01T07:30:00Z'), '自定义范围 to 按本地时间换算为 UTC');
  checkIncludes(await text('history-range-label'), '2026-11-25 08:00:00', '自定义范围标签显示本地时间起点');
  checkIncludes(await text('history-range-label'), '2026-12-01 15:30:00', '自定义范围标签显示本地时间终点');
  checkEqual(await byId('history-preset-24h').getAttribute('aria-pressed'), 'false', '自定义范围下快捷预设不再高亮');
  const customLaser = await chartInfo('laser_power');
  check(Number(customLaser.merged) > 0, '长程自定义范围仍由服务端合并显示');
  check(Number(customLaser.visiblePoints) <= 1200, '每路显示点数不超过 max_points=1200');

  await hoverChartAt('laser_power', Date.parse('2026-12-01T07:15:00Z'));
  await until(async () => (await byId('history-cursor-future').count()) === 1, '游标晚于最后提交时显示提示');
  checkIncludes(await text('history-cursor-future'), '晚于最后提交时间', '最后提交之后的时间明确提示数据尚未提交');
  checkEqual(await byId('history-cursor-row-laser_power').getAttribute('data-found'), 'false', '最后提交之后没有统计点（不显示内存数据）');
  checkEqual(await byId('history-definition-laser_power').getAttribute('data-version'), '2', '最后提交之后仅展示区间末定义（不读内存新定义）');
  checkIncludes(await text('history-cursor-device'), '采集正常', '最后提交之后设备状态取已记录的最后事件（healthy）');
  await shot('06-custom-future', false);
  await page.mouse.move(8, 8);
  await page.keyboard.press('Escape');

  const requestCountBeforeInvalid = log.requests.length;
  await byId('history-from').fill('2026-12-02T00:00:00');
  await byId('history-to').fill('2026-12-01T00:00:00');
  await click('history-apply-range');
  await byId('history-range-error').waitFor();
  checkIncludes(await text('history-range-error'), '起始时间必须早于结束时间', '无效自定义范围给出明确错误');
  await sleep(320);
  checkEqual(log.requests.length, requestCountBeforeInvalid, '无效范围不发送 items/series 请求');
  await click('history-preset-24h');
  await waitView((candidate) => candidate.from === Date.parse('2026-11-30T06:00:00Z') && candidate.to === Date.parse('2026-12-01T06:00:00Z'), '回到 24h 默认范围');
  await waitSeriesSettled('laser_power');
  checkEqual((await text('history-selection-count')).replace(/\s+/g, ' ').trim(), '已选 3 / 可选 4', '回到快捷范围后恢复默认 3 路选择');

  console.log('\n[9] 7 天快捷范围（长程跨月）');
  await click('history-preset-7d');
  await waitView((candidate) => candidate.from === Date.parse('2026-11-24T06:00:00Z') && candidate.to === Date.parse('2026-12-01T06:00:00Z'), '7 天范围');
  await waitSeriesSettled('laser_power');
  checkIncludes(await text('history-view-span'), '7 天', '7 天快捷范围跨度显示正确');
  checkEqual(await byId('history-preset-7d').getAttribute('aria-pressed'), 'true', '7 天预设高亮');
  const sevenDayLaser = await chartInfo('laser_power');
  check(Number(sevenDayLaser.merged) > 0 && Number(sevenDayLaser.visiblePoints) <= 1200, '7 天范围合并显示且每路 ≤1200 点');
  check(Number(sevenDayLaser.runs) >= 4, '7 天范围仍保留定义/分段/缺口断线');
  checkEqual(await byId('gap-legend-queue_drop').getAttribute('data-count'), '1', '7 天范围缺口图例仍统计正确');
  await click('history-preset-24h');
  await waitView((candidate) => candidate.from === Date.parse('2026-11-30T06:00:00Z'), '回到 24h');
  await waitSeriesSettled('laser_power');

  console.log('\n[10] CSV 超限错误态（413 不导航、不丢失页面）');
  await click('history-preset-30d');
  await waitView((candidate) => candidate.from === Date.parse('2026-11-01T06:00:00Z'), '30 天范围');
  await waitSeriesSettled('laser_power');
  allowHttpErrorConsole = true;
  await byId('history-csv').scrollIntoViewIfNeeded();
  await click('history-csv');
  await byId('history-csv-error').waitFor({ timeout: 10000 });
  const csvError = await text('history-csv-error');
  checkIncludes(csvError, '200,000', 'CSV 超限错误展示行数上限提示');
  checkIncludes(csvError, '缩小时间范围', 'CSV 超限错误给出缩小范围建议');
  await sleep(250);
  allowHttpErrorConsole = false;
  check((await byId('history-chart-laser_power').count()) === 1, 'CSV 413 后仍停留在回放页（链接被拦截并展示错误）');
  await click('history-preset-24h');
  await waitView((candidate) => candidate.from === Date.parse('2026-11-30T06:00:00Z'), '回到 24h 基准');
  await waitSeriesSettled('laser_power');

  console.log('\n[11] 错误态：meta / items / series / summary');
  allowHttpErrorConsole = true;
  state.failMeta = true;
  await page.reload({ waitUntil: 'domcontentloaded' });
  await byId('history-meta-error').waitFor();
  checkIncludes(await text('history-meta-error'), '历史元数据读取失败（合成故障）', '元数据读取失败显示错误态与原因');
  checkIncludes(await text('history-meta-error'), 'HTTP 500', '错误态展示 HTTP 状态');
  checkEqual(await byId('history-chart-laser_power').count(), 0, '元数据失败时不渲染误导性图表');
  await shot('07-meta-error');
  state.failMeta = false;
  await click('history-retry');
  await waitSeriesSettled('laser_power');
  await sleep(200);
  allowHttpErrorConsole = false;
  checkEqual((await page.locator('[data-testid^="history-chart-"]').count()), 3, '“重试读取”后恢复默认 3 图');

  // meta 刷新失败：保留旧内容并显示横幅。
  allowHttpErrorConsole = true;
  state.failMeta = true;
  await click('history-refresh');
  await byId('history-refresh-error').waitFor();
  checkIncludes(await text('history-refresh-error'), '刷新失败', '刷新 meta 失败显示横幅');
  checkEqual(await page.locator('[data-testid^="history-chart-"]').count(), 3, '刷新 meta 失败时保留上次成功内容');
  state.failMeta = false;
  await click('history-refresh-retry');
  await until(async () => (await byId('history-refresh-error').count()) === 0, '刷新重试清除错误横幅');
  await waitSeriesSettled('laser_power');
  await sleep(200);
  allowHttpErrorConsole = false;
  check(true, '刷新重试成功后清除错误横幅');

  // items 失败：错误提示 + 重试。
  allowHttpErrorConsole = true;
  state.failItems = true;
  await click('history-refresh');
  await byId('history-items-error').waitFor();
  checkIncludes(await text('history-items-error'), '测量项读取失败（合成故障）', 'items 读取失败显示错误态');
  state.failItems = false;
  await click('history-items-retry');
  await waitSeriesSettled('laser_power');
  await sleep(200);
  allowHttpErrorConsole = false;
  checkEqual((await page.locator('[data-testid^="history-chart-"]').count()), 3, 'items 重试后恢复 3 图');

  // series 失败：错误面板 + 重试（视图此时保持默认，用放大触发一次 series 请求）。
  allowHttpErrorConsole = true;
  state.failSeries = true;
  await click('history-zoom-in');
  await byId('history-series-error').waitFor();
  checkIncludes(await text('history-series-error'), '曲线读取失败（合成故障）', 'series 读取失败显示错误面板与原因');
  checkEqual(await byId('history-reset-view').count(), 1, 'series 失败时保留视野工具栏，可重置后再重试');
  state.failSeries = false;
  await click('history-series-retry');
  await waitSeriesSettled('laser_power');
  await until(async () => (await byId('history-series-error').count()) === 0, 'series 重试清除错误');
  await sleep(200);
  allowHttpErrorConsole = false;
  checkEqual((await page.locator('[data-testid^="history-chart-"]').count()), 3, 'series 重试后恢复 3 图');
  await click('history-reset-view');
  await waitView((candidate) => candidate.from === candidate.baseFrom && candidate.to === candidate.baseTo, '错误恢复后回到基准视图');
  await waitSeriesSettled('laser_power');

  // summary 失败：错误提示 + 重试。
  allowHttpErrorConsole = true;
  state.failSummary = true;
  await dragSelect('laser_power', Date.parse('2026-11-30T20:00:00Z'), Date.parse('2026-11-30T20:40:00Z'));
  await byId('history-summary-error').waitFor({ timeout: 9000 });
  checkIncludes(await text('history-summary-error'), '选区统计失败（合成故障）', 'summary 读取失败显示错误态');
  state.failSummary = false;
  await click('history-summary-retry');
  await until(async () => (await byId('history-summary-item-laser_power').count()) === 1 && (await byId('history-summary-loading').count()) === 0, 'summary 重试成功');
  await sleep(200);
  allowHttpErrorConsole = false;
  checkIncludes(await text('history-summary-item-laser_power'), '均值', 'summary 重试后恢复统计结果');
  await click('history-selection-clear');
  await byId('history-summary-empty').waitFor();
  await page.mouse.move(8, 8);
  await page.keyboard.press('Escape');

  console.log('\n[12] 主题与桌面布局');
  await byId('history-theme').click();
  await until(async () => page.evaluate(() => document.querySelector('.history-app')?.classList.contains('graphite') === true), '切换石墨主题');
  const darkVar = await page.evaluate(() => getComputedStyle(document.querySelector('.history-app')).getPropertyValue('--h-plot-bg').trim());
  checkEqual(darkVar, '#1b1d20', '石墨主题切换画布/界面配色变量');
  await shot('08-dark');
  await byId('history-theme').click();
  await until(async () => page.evaluate(() => document.querySelector('.history-app')?.classList.contains('graphite') === false), '切回陶白主题');

  const layoutProblems = [];
  for (const [width, height] of [[1440, 900], [1280, 720], [1920, 1080]]) {
    await page.setViewportSize({ width, height });
    await sleep(220);
    const dims = await page.evaluate(() => {
      const el = document.scrollingElement;
      const charts = [...document.querySelectorAll('[data-testid^="history-chart-"] canvas')].map((canvas) => Math.round(canvas.getBoundingClientRect().width));
      const header = document.querySelector('.h-topbar');
      return {
        pageWidth: el.scrollWidth,
        innerWidth: window.innerWidth,
        charts,
        headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
      };
    });
    if (dims.pageWidth > dims.innerWidth + 1 || dims.headerOverflow > 2 || dims.charts.some((w) => w < 400)) {
      layoutProblems.push({ width, height, dims });
    }
    if (width === 1280) await shot('09-1280', false);
    if (width === 1920) await shot('10-1920', false);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await sleep(150);
  checkEqual(JSON.stringify(layoutProblems), '[]', '1440 / 1280 / 1920 桌面宽度无横向溢出，图表画布宽度合理');
  check(true, '桌面布局检查完成（1440×900、1280×720、1920×1080）');

  console.log('\n[13] 只读与请求审计');
  const apiRequests = log.requests.filter((request) => request.path.startsWith('/api/'));
  check(apiRequests.length > 0, `合成服务共收到 ${apiRequests.length} 次 API 请求`);
  check(apiRequests.every((request) => request.method === 'GET'), '服务端收到的全部 API 请求均为 GET（无写请求）');
  const allowedApi = new Set(['/api/history/meta', '/api/history/items', '/api/history/series', '/api/history/summary', '/api/history/export.csv']);
  const unexpectedApi = apiRequests.filter((request) => !allowedApi.has(request.path));
  checkEqual(JSON.stringify(unexpectedApi.map((request) => request.path)), '[]', 'API 请求仅限 meta/items/series/summary/export.csv');
  const livePaths = apiRequests.filter((request) => /^\/api\/(state|feedback|stream|config|measurements|device|status)/.test(request.path));
  checkEqual(livePaths.length, 0, '未请求任何实时接口（/api/state、/api/feedback、/api/stream 等）');
  checkEqual(apiRequests.some((request) => /^\/api\/(?!history\/)/.test(request.path)), false, '没有请求 /api/history 前缀以外的 API');
  const counts = {};
  for (const request of apiRequests) counts[request.path] = (counts[request.path] ?? 0) + 1;
  check(apiRequests.every((request) => request.method === 'GET'), '全部请求为只读 GET');
  check((counts['/api/history/export.csv'] ?? 0) >= 2, `CSV 接口被请求 ${counts['/api/history/export.csv'] ?? 0} 次（成功下载 + 413 错误）`);
  check((counts['/api/history/summary'] ?? 0) >= 3, `summary 接口被请求 ${counts['/api/history/summary'] ?? 0} 次（拖拽/键盘/重试）`);
  check((counts['/api/history/series'] ?? 0) >= 8, `series 接口被请求 ${counts['/api/history/series'] ?? 0} 次（初始/缩放/平移/多选/范围）`);

  const browserApi = browserRequests.filter((request) => request.url.includes('/api/'));
  check(browserApi.length > 0, `浏览器共发出 ${browserApi.length} 次 API 请求`);
  check(browserApi.every((request) => request.method === 'GET'), '浏览器发出的 API 请求全部为 GET');
  check(browserApi.every((request) => request.url.startsWith(base + '/api/history/')), '浏览器只向同源 /api/history/* 发请求');
  check(!browserApi.some((request) => /\/(state|feedback|stream|config|measurements|device)(\?|\/|$)/.test(request.url.replace(base, ''))), '浏览器未请求实时状态/反馈/流/配置/测量/设备接口');
  const external = browserRequests.filter((request) => {
    const url = request.url;
    return !(url.startsWith(base + '/') || url.startsWith('blob:') || url.startsWith('data:') || url === 'about:blank');
  });
  checkEqual(JSON.stringify(external.map((request) => request.url)), '[]', '浏览器没有访问回环服务之外的地址');
  const postLike = browserRequests.filter((request) => !['GET', 'HEAD'].includes(request.method));
  checkEqual(JSON.stringify(postLike.map((request) => request.method + ' ' + request.url)), '[]', '浏览器没有发送任何非 GET/HEAD 请求');
  checkEqual(JSON.stringify(wsUrls), '[]', '页面未建立任何 WebSocket 连接');
  const fetches = browserRequests.filter((request) => request.type === 'fetch' || request.type === 'xhr');
  check(fetches.length > 0 && fetches.every((request) => request.method === 'GET' && request.url.startsWith(base + '/api/history/')), '页面 fetch/XHR 仅用于 /api/history/* 的 GET 读取');
  checkEqual(JSON.stringify(errors), '[]', '无 pageerror、无预期之外的 console error');
  check(expectedConsole.length > 0, `注入的 HTTP 500/413 错误共 ${expectedConsole.length} 条 console 记录，均已按预期处理`);
  checkEqual(wsUrls.length, 0, '无 WebSocket 连接（再次确认）');

  await shot('11-final');
}

let exitCode = 0;
try {
  await run();
  console.log(`\n独立回放前端浏览器检查通过：${checks} 项断言，耗时 ${((Date.now() - startedAt) / 1000).toFixed(1)} s`);
  console.log('截图目录', shots);
} catch (error) {
  exitCode = 1;
  console.error('\n浏览器检查失败：', error?.stack ?? error);
  console.error('errors:', errors.slice(0, 10));
  console.error('最近请求:', log.requests.slice(-12).map((request) => `${request.method} ${request.path}${request.search}`));
  await shot('error').catch(() => undefined);
  console.error('失败截图目录', shots);
} finally {
  await browser.close().catch(() => undefined);
  await new Promise((resolve) => server.close(resolve));
}
process.exit(exitCode);
