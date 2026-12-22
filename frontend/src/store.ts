/**
 * 浏览器端交互状态与动作。
 *
 * 权威划分：
 *  - `scope.state` 只来自 GET /api/state 或 WebSocket state 消息；
 *  - 草稿（deviceDraft / measurementDraft / rawConfig）只在读取配置或用户编辑时变化，
 *    状态推送绝不覆盖正在编辑的草稿；
 *  - 只有 ok:true 且 outcome === 'applied' 的回执才标记“已应用”；未知结果只重读状态，
 *    不自动重试任何写请求；
 *  - 波形与读数都带代次/revision 匹配检查，身份变化立即清除旧显示。
 */

import { computed, reactive } from 'vue';
import * as api from './api';
import {
  asRecord,
  buildConfigDoc,
  cloneJson,
  createMeasurementRow,
  deviceDraftFromConfig,
  devicePayloadSignature,
  isPlainRecord,
  MAX_MEASUREMENT_ROWS,
  makeDefaultDeviceDraft,
  measurementDraftFromConfig,
  normalizeSpec,
  specsSignature,
  validateDeviceDraft,
  validateMeasurementDraft,
  type DeviceDraft,
  type DeviceValidation,
  type MeasurementDraftRow,
  type MeasurementValidation,
} from './drafts';
import { errorMessage, formatClock, type Tone } from './format';
import type {
  ActiveConfigDto,
  ConfigResponse,
  DeviceStatusDto,
  FeedbackStateDto,
  FittedSnapshotDto,
  HttpResult,
  JsonObject,
  MeasurementSpecDto,
  MeasurementStateDto,
  PlateauQualityDto,
  StateDto,
  WaveformChannelDto,
  WaveformData,
} from './types';

export const MAX_VISIBLE_CHANNELS = 4;
export const STREAM_POINTS = 1000;
export const STREAM_HZ = 10;
export const DEFAULT_VISIBLE_CHANNELS = [0, 1, 2, 3] as const;

/* ── 反馈模型 ─────────────────────────────────────────── */

export type WsStatus = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed';

export type CommandPhase = 'idle' | 'pending' | 'applied' | 'failed' | 'unknown';

export interface CommandFeedback {
  phase: CommandPhase;
  /** 本地生成的等待编号：服务端 request_id 只在回执返回时可得。 */
  localRequestId: string | null;
  requestId: string | null;
  changeId: number | null;
  outcome: string | null;
  message: string;
  errorCode: string | null;
  httpStatus: number | null;
  revision?: number | null;
}

export interface ConfigFeedback {
  phase: 'idle' | 'pending' | 'saved' | 'reloaded' | 'failed' | 'unknown';
  localRequestId: string | null;
  message: string;
  source: string | null;
  errorCode: string | null;
  httpStatus: number | null;
}

function idleCommand(): CommandFeedback {
  return {
    phase: 'idle',
    localRequestId: null,
    requestId: null,
    changeId: null,
    outcome: null,
    message: '',
    errorCode: null,
    httpStatus: null,
  };
}

function idleConfigFeedback(): ConfigFeedback {
  return { phase: 'idle', localRequestId: null, message: '', source: null, errorCode: null, httpStatus: null };
}

/* ── 响应式状态 ───────────────────────────────────────── */

export interface ScopeStore {
  bootStarted: boolean;
  bootDone: boolean;
  state: StateDto | null;
  stateError: string | null;
  stateRefreshing: boolean;
  stateLoadedAt: number | null;
  stateLoadedPerf: number | null;
  wsStatus: WsStatus;
  wsError: string | null;
  wsRetryCount: number;
  wsLastMessageAt: number | null;
  wsConnectedAt: number | null;
  rawConfig: JsonObject | null;
  configSource: string;
  feedbackSource: string;
  configLoadedAt: number | null;
  configLoadedOnce: boolean;
  draftsReady: boolean;
  configError: string | null;
  configLoading: boolean;
  deviceDraft: DeviceDraft;
  measurementDraft: MeasurementDraftRow[];
  deviceLoadNotes: string[];
  configFeedback: ConfigFeedback;
  deviceFeedback: CommandFeedback;
  measurementFeedback: CommandFeedback;
  lastAppliedDeviceSignature: string | null;
  selectedChannels: number[];
  waveform: WaveformData | null;
  waveformReceivedAt: number | null;
  liveMeasurement: FittedSnapshotDto | null;
  liveMeasurementReceivedAt: number | null;
  nowPerf: number;
  hasSessionCookie: boolean;
}

export const scope = reactive<ScopeStore>({
  bootStarted: false,
  bootDone: false,
  state: null,
  stateError: null,
  stateRefreshing: false,
  stateLoadedAt: null,
  stateLoadedPerf: null,
  wsStatus: 'idle',
  wsError: null,
  wsRetryCount: 0,
  wsLastMessageAt: null,
  wsConnectedAt: null,
  rawConfig: null,
  configSource: '',
  feedbackSource: '',
  configLoadedAt: null,
  configLoadedOnce: false,
  draftsReady: false,
  configError: null,
  configLoading: false,
  deviceDraft: makeDefaultDeviceDraft(),
  measurementDraft: [],
  deviceLoadNotes: [],
  configFeedback: idleConfigFeedback(),
  deviceFeedback: idleCommand(),
  measurementFeedback: idleCommand(),
  lastAppliedDeviceSignature: null,
  selectedChannels: [...DEFAULT_VISIBLE_CHANNELS],
  waveform: null,
  waveformReceivedAt: null,
  liveMeasurement: null,
  liveMeasurementReceivedAt: null,
  nowPerf: typeof performance !== 'undefined' ? performance.now() : 0,
  hasSessionCookie: false,
});

/* ── 派生值 ───────────────────────────────────────────── */

export const deviceValidation = computed<DeviceValidation>(() =>
  validateDeviceDraft(scope.deviceDraft),
);

export const measurementValidation = computed<MeasurementValidation>(() =>
  validateMeasurementDraft(scope.measurementDraft, scope.deviceDraft),
);

export const currentDeviceSignature = computed<string | null>(() =>
  devicePayloadSignature(deviceValidation.value),
);

export const deviceDraftMatchesApplied = computed<boolean>(() => {
  if (scope.lastAppliedDeviceSignature === null || currentDeviceSignature.value === null) return false;
  return currentDeviceSignature.value === scope.lastAppliedDeviceSignature;
});

/** 当前已生效测量定义（来自权威 state；未知时空数组并另行显示未知）。 */
export const activeSpecs = computed<MeasurementSpecDto[]>(() => {
  const st = scope.state;
  if (!st || !st.measurement.known) return [];
  return st.measurement.specs;
});

/**
 * 当前有效读数：只接受与当前设备代次/来源、当前测量 revision 都匹配的快照。
 * 同时在 WS measurement 与 state.latest_fitted 之间取帧号更新者。
 */
export const activeFitted = computed<FittedSnapshotDto | null>(() => {
  const st = scope.state;
  if (!st || !st.device.known || !st.measurement.known) return null;
  const generation = st.device.generation;
  const source = st.device.source;
  const revision = st.measurement.revision;

  const live = scope.liveMeasurement;
  const liveOk =
    live !== null &&
    live.device_generation === generation &&
    live.measurement_revision === revision &&
    live.source === source;
  const latest = st.latest_fitted;
  const latestOk =
    latest !== null &&
    latest.device_generation === generation &&
    latest.measurement_revision === revision &&
    latest.source === source;

  if (liveOk && latestOk) {
    return (live.sequence_num ?? -1) >= (latest.sequence_num ?? -1) ? live : latest;
  }
  if (liveOk) return live;
  if (latestOk) return latest;
  return null;
});

export const waveformAgeMs = computed<number | null>(() => {
  const wf = scope.waveform;
  if (!wf) return null;
  const received = scope.waveformReceivedAt;
  const elapsed = received !== null ? Math.max(0, scope.nowPerf - received) : 0;
  return Math.max(0, wf.age_s * 1000) + elapsed;
});

export const activeFittedAgeMs = computed<number | null>(() => {
  const fitted = activeFitted.value;
  if (!fitted) return null;
  const isLive = fitted === scope.liveMeasurement;
  const base = isLive ? scope.liveMeasurementReceivedAt : scope.stateLoadedPerf;
  const elapsed = base !== null ? Math.max(0, scope.nowPerf - base) : 0;
  return Math.max(0, fitted.age_s * 1000) + elapsed;
});

/** 草稿是否与当前已生效测量一致；null 表示无法比较（状态未知或草稿无效）。 */
export const measurementDraftMatchesActive = computed<boolean | null>(() => {
  const st = scope.state;
  if (!st || !st.measurement.known) return null;
  if (!measurementValidation.value.ok) return false;
  return (
    specsSignature(measurementValidation.value.specs) ===
    specsSignature(st.measurement.specs.map((spec) => normalizeSpec(spec)))
  );
});

export interface ConnectionInfo {
  code: string;
  label: string;
  tone: Tone;
  detail: string;
}

export const connectionInfo = computed<ConnectionInfo>(() => {
  switch (scope.wsStatus) {
    case 'open':
      return {
        code: 'CONNECTED',
        label: '已连接',
        tone: 'ok',
        detail: scope.wsLastMessageAt
          ? `最近消息 ${formatClock(scope.wsLastMessageAt)}`
          : '已连接，等待服务消息',
      };
    case 'connecting':
      return { code: 'CONNECTING', label: '连接中…', tone: 'info', detail: '正在建立同源 WebSocket 波形流' };
    case 'reconnecting':
      return {
        code: 'RECONNECTING',
        label: `重连中（第 ${scope.wsRetryCount} 次）`,
        tone: 'warn',
        detail: '连接断开，稍后自动重连；重连只读取实际状态，不会重放旧命令。',
      };
    case 'closed':
      return {
        code: 'DISCONNECTED',
        label: '未连接',
        tone: 'danger',
        detail: scope.wsError || '波形流已断开',
      };
    default:
      return { code: 'IDLE', label: '未连接', tone: 'idle', detail: '等待初始化' };
  }
});

/** 某一已生效 tag 的当前读数状态（只从匹配代次/revision 的 activeFitted 取值）。 */
export type TagReading =
  | { kind: 'value'; value: number }
  | { kind: 'invalid'; reason: string }
  | { kind: 'waiting' };

export function readingForTag(tag: string): TagReading {
  const fitted = activeFitted.value;
  if (!fitted) return { kind: 'waiting' };
  const reason = fitted.invalid_reasons[tag];
  if (typeof reason === 'string' && reason) return { kind: 'invalid', reason };
  const value = fitted.measurements[tag];
  if (typeof value === 'number' && Number.isFinite(value)) return { kind: 'value', value };
  return { kind: 'waiting' };
}

/* ── state 规范化：未知字段不默认成健康/空闲 ───────────── */

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function boolOrNull(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function normalizeActiveConfig(raw: unknown): ActiveConfigDto | null {
  if (!isPlainRecord(raw)) return null;
  return {
    device_name: typeof raw.device_name === 'string' ? raw.device_name : '',
    ai_channels: typeof raw.ai_channels === 'string' ? raw.ai_channels : '',
    sample_rate: finiteOr(raw.sample_rate, 0),
    record_length: finiteOr(raw.record_length, 0),
    acquisition_mode: typeof raw.acquisition_mode === 'string' ? raw.acquisition_mode : '',
    terminal_config: typeof raw.terminal_config === 'string' ? raw.terminal_config : '',
    read_timeout: finiteOr(raw.read_timeout, 0),
    trigger_source: typeof raw.trigger_source === 'string' ? raw.trigger_source : '',
    trigger_slope: typeof raw.trigger_slope === 'string' ? raw.trigger_slope : '',
    trigger_level: finiteOr(raw.trigger_level, 0),
  };
}

function normalizeDeviceStatus(raw: unknown): DeviceStatusDto {
  const r = asRecord(raw);
  return {
    known: r.known === true,
    generation: finiteOr(r.generation, 0),
    source: typeof r.source === 'string' ? r.source : '',
    state: typeof r.state === 'string' ? r.state : '',
    message: typeof r.message === 'string' ? r.message : '',
    config_revision: finiteOr(r.config_revision, 0),
    active: normalizeActiveConfig(r.active),
    silence_timeout_s: finiteOr(r.silence_timeout_s, 0),
    incident_id: typeof r.incident_id === 'string' ? r.incident_id : '',
    recovery_attempt: finiteOr(r.recovery_attempt, 0),
    requires_attention: r.requires_attention === true,
    output_allowed: boolOrNull(r.output_allowed),
  };
}

function normalizeMeasurementState(raw: unknown): MeasurementStateDto {
  const r = asRecord(raw);
  const specsRaw = Array.isArray(r.specs) ? r.specs : [];
  const tagVersions: Record<string, number> = {};
  for (const [key, value] of Object.entries(asRecord(r.tag_versions))) {
    if (typeof value === 'number' && Number.isFinite(value)) tagVersions[key] = value;
  }
  return {
    known: r.known === true,
    revision: finiteOr(r.revision, 0),
    specs: specsRaw.filter(isPlainRecord).map((spec) => normalizeSpec(spec as Partial<MeasurementSpecDto>)),
    tag_versions: tagVersions,
  };
}

function normalizeFitted(raw: unknown): FittedSnapshotDto | null {
  if (!isPlainRecord(raw)) return null;
  const measurements: Record<string, number> = {};
  for (const [key, value] of Object.entries(asRecord(raw.measurements))) {
    if (typeof value === 'number' && Number.isFinite(value)) measurements[key] = value;
  }
  const invalid: Record<string, string> = {};
  for (const [key, value] of Object.entries(asRecord(raw.invalid_reasons))) {
    if (typeof value === 'string' && value) invalid[key] = value;
  }
  const quality: Record<string, PlateauQualityDto> = {};
  for (const [key, value] of Object.entries(asRecord(raw.plateau_quality))) {
    if (isPlainRecord(value)) quality[key] = { ...value } as PlateauQualityDto;
  }
  return {
    sequence_num: finiteOr(raw.sequence_num, 0),
    source: typeof raw.source === 'string' ? raw.source : '',
    device_generation: finiteOr(raw.device_generation, 0),
    measurement_revision: finiteOr(raw.measurement_revision, 0),
    acquired_at: finiteOr(raw.acquired_at, 0),
    age_s: Math.max(0, finiteOr(raw.age_s, 0)),
    pipeline_latency_ms: Math.max(0, finiteOr(raw.pipeline_latency_ms, 0)),
    measurements,
    invalid_reasons: invalid,
    plateau_quality: quality,
  };
}

function normalizeFeedback(raw: unknown): FeedbackStateDto {
  const r = asRecord(raw);
  if (r.known !== true) return { known: false };
  return {
    known: true,
    running_count: finiteOr(r.running_count, 0),
    total_count: finiteOr(r.total_count, 0),
    workers: Array.isArray(r.workers) ? r.workers : [],
  };
}

function normalizeState(raw: unknown): StateDto | null {
  if (!isPlainRecord(raw)) return null;
  // 缺少 device / measurement 投影或服务实例标识时，不把它当成“空闲/健康”的状态。
  if (!isPlainRecord(raw.device) || !isPlainRecord(raw.measurement)) return null;
  if (typeof raw.instance_id !== 'string' || !raw.instance_id.trim()) return null;
  return {
    ok: raw.ok === true,
    instance_id: raw.instance_id,
    mock: boolOrNull(raw.mock),
    running: boolOrNull(raw.running),
    device: normalizeDeviceStatus(raw.device),
    measurement: normalizeMeasurementState(raw.measurement),
    latest_fitted: normalizeFitted(raw.latest_fitted),
    feedback: normalizeFeedback(raw.feedback),
  };
}

/** 同一实例内，代次/revision/config_revision 均单调递增；旧快照不得覆盖新状态。 */
function stateIsOlder(next: StateDto, current: StateDto): boolean {
  if (!current.instance_id || current.instance_id !== next.instance_id) return false;
  if (current.device.known && next.device.known) {
    if (next.device.generation < current.device.generation) return true;
    if (
      next.device.generation === current.device.generation &&
      next.device.config_revision < current.device.config_revision
    ) {
      return true;
    }
  }
  if (
    current.measurement.known &&
    next.measurement.known &&
    next.measurement.revision < current.measurement.revision
  ) {
    return true;
  }
  return false;
}

/** 代次 / 来源 / 测量 revision 变化或未知状态切换时，立即清除旧波形与旧读数。 */
function shouldClearTransient(prev: StateDto, next: StateDto): boolean {
  if (prev.instance_id !== next.instance_id) return true;
  if (prev.device.known !== next.device.known) return true;
  if (prev.device.known && next.device.known) {
    if (prev.device.generation !== next.device.generation) return true;
    if (prev.device.source !== next.device.source) return true;
  }
  if (prev.measurement.known !== next.measurement.known) return true;
  if (
    prev.measurement.known &&
    next.measurement.known &&
    prev.measurement.revision !== next.measurement.revision
  ) {
    return true;
  }
  return false;
}

type ApplyStateResult = 'applied' | 'stale' | 'invalid';

function clearTransientData(): void {
  scope.waveform = null;
  scope.waveformReceivedAt = null;
  scope.liveMeasurement = null;
  scope.liveMeasurementReceivedAt = null;
}

function clearWaveform(): void {
  scope.waveform = null;
  scope.waveformReceivedAt = null;
}

function applyState(raw: unknown, _origin: 'http' | 'ws'): ApplyStateResult {
  const next = normalizeState(raw);
  if (!next) return 'invalid';
  const prev = scope.state;
  if (prev && stateIsOlder(next, prev)) return 'stale';
  if (!prev || shouldClearTransient(prev, next)) clearTransientData();
  scope.state = next;
  scope.stateLoadedAt = Date.now();
  scope.stateLoadedPerf = performance.now();
  scope.stateError = null;
  return 'applied';
}

/* ── 读取 state / config ──────────────────────────────── */

let stateRequestSeq = 0;
let configRequestSeq = 0;

export async function refreshState(): Promise<boolean> {
  const seq = ++stateRequestSeq;
  scope.stateRefreshing = true;
  try {
    const res = await api.getState();
    if (!res.ok || res.data === null) throw new Error(res.message || '状态请求失败');
    const result = applyState(res.data, 'http');
    if (result === 'invalid') throw new Error('响应结构不符合 /api/state 契约');
    if (seq === stateRequestSeq) scope.stateError = null;
    return true;
  } catch (error) {
    if (seq === stateRequestSeq) scope.stateError = `读取服务状态失败：${errorMessage(error)}`;
    return false;
  } finally {
    if (seq === stateRequestSeq) scope.stateRefreshing = false;
  }
}

interface ConfigFetchResult {
  ok: boolean;
  data: ConfigResponse | null;
  message: string;
}

/**
 * 读取配置并回填草稿（preserveDrafts=false）或仅刷新“已存储配置”视图（preserveDrafts=true）。
 * 读取永远不触发任何写请求、不应用到设备/测量/反馈。
 */
async function fetchAndApplyConfig(preserveDrafts: boolean): Promise<ConfigFetchResult> {
  const seq = ++configRequestSeq;
  scope.configLoading = true;
  try {
    const res = await api.getConfig();
    if (!res.ok || res.data === null) {
      return { ok: false, data: null, message: res.message || '配置请求失败' };
    }
    const raw = res.data;
    if (!isPlainRecord(raw.config)) {
      return { ok: false, data: null, message: '响应缺少 config 对象（结构不符合 /api/config 契约）' };
    }
    if (seq !== configRequestSeq) {
      return { ok: false, data: null, message: '已被更新的配置读取请求取代' };
    }
    const data: ConfigResponse = {
      ok: raw.ok === true,
      source: typeof raw.source === 'string' ? raw.source : 'unknown',
      feedback_source: typeof raw.feedback_source === 'string' ? raw.feedback_source : 'unknown',
      config: cloneJson(raw.config as JsonObject),
    };
    scope.rawConfig = data.config;
    scope.configSource = data.source;
    scope.feedbackSource = data.feedback_source ?? 'unknown';
    scope.configLoadedAt = Date.now();
    scope.configLoadedOnce = true;
    scope.configError = null;
    if (!preserveDrafts) {
      const loaded = deviceDraftFromConfig(data.config);
      scope.deviceDraft = loaded.draft;
      scope.deviceLoadNotes = loaded.notes;
      scope.measurementDraft = measurementDraftFromConfig(data.config);
    }
    return { ok: true, data, message: '' };
  } catch (error) {
    return { ok: false, data: null, message: errorMessage(error) };
  } finally {
    if (seq === configRequestSeq) {
      scope.configLoading = false;
      scope.draftsReady = true;
    }
  }
}

/** 显式“重新读取”：覆盖设备/测量草稿为已保存配置；不会自动应用。 */
export async function reloadConfig(): Promise<void> {
  if (scope.configLoading || scope.configFeedback.phase === 'pending') return;
  const result = await fetchAndApplyConfig(false);
  if (result.ok && result.data) {
    scope.configFeedback = {
      phase: 'reloaded',
      localRequestId: null,
      message: `已重新读取配置草稿（来源：${result.data.source}）；未自动应用到设备、测量或反馈。`,
      source: result.data.source,
      errorCode: null,
      httpStatus: 200,
    };
  } else {
    scope.configError = `读取配置失败：${result.message}`;
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message: `重新读取配置失败：${result.message}`,
      source: null,
      errorCode: null,
      httpStatus: null,
    };
  }
}

/* ── WebSocket 波形流 ────────────────────────────────── */

let socket: WebSocket | null = null;
let socketSeq = 0;
let reconnectTimer: number | null = null;
let clockTimer: number | null = null;

/** 同源 WS URL：不硬编码主机/端口，channels 为 0-based 升序列表。 */
export function buildStreamUrl(channels: number[]): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const params = new URLSearchParams({
    channels: channels.join(','),
    points: String(STREAM_POINTS),
    hz: String(STREAM_HZ),
  });
  return `${protocol}//${window.location.host}/api/stream?${params.toString()}`;
}

function clearReconnectTimer(): void {
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function handleWsMessage(payload: unknown): void {
  if (typeof payload !== 'string') return;
  let parsed: unknown;
  try {
    parsed = JSON.parse(payload);
  } catch {
    return;
  }
  if (!isPlainRecord(parsed)) return;
  scope.wsLastMessageAt = Date.now();
  const type = parsed.type;
  if (type === 'state') {
    applyState(parsed.data, 'ws');
  } else if (type === 'waveform') {
    acceptWaveform(parsed.data);
  } else if (type === 'measurement') {
    acceptMeasurement(parsed.data);
  } else if (type === 'error') {
    const data = asRecord(parsed.data);
    const message = typeof data.message === 'string' && data.message.trim() ? data.message.trim() : '波形流返回错误';
    scope.wsError = message;
  }
}

/** 只接受与当前设备代次/来源匹配的波形；不把 null 值替换成 0。 */
function acceptWaveform(raw: unknown): void {
  if (!isPlainRecord(raw)) return;
  const st = scope.state;
  if (!st || !st.device.known) return;
  if (typeof raw.device_generation !== 'number' || raw.device_generation !== st.device.generation) return;
  if (typeof raw.source !== 'string' || raw.source !== st.device.source) return;
  if (!Array.isArray(raw.time_ms) || !Array.isArray(raw.channels)) return;
  const timeMs: number[] = [];
  for (const entry of raw.time_ms) {
    timeMs.push(typeof entry === 'number' && Number.isFinite(entry) ? entry : Number.NaN);
  }
  const channels: WaveformChannelDto[] = [];
  for (const chRaw of raw.channels) {
    if (!isPlainRecord(chRaw)) continue;
    if (typeof chRaw.channel !== 'number' || !Array.isArray(chRaw.values)) continue;
    const values: Array<number | null> = chRaw.values.map((value) =>
      typeof value === 'number' && Number.isFinite(value) ? value : null,
    );
    channels.push({ channel: chRaw.channel, values });
  }
  if (timeMs.length === 0 || channels.length === 0) return;
  scope.waveform = {
    source: raw.source,
    device_generation: raw.device_generation,
    sequence_num: finiteOr(raw.sequence_num, 0),
    sample_rate: finiteOr(raw.sample_rate, 0),
    n_samples: finiteOr(raw.n_samples, 0),
    points: finiteOr(raw.points, timeMs.length),
    age_s: Math.max(0, finiteOr(raw.age_s, 0)),
    time_ms: timeMs,
    channels,
  };
  scope.waveformReceivedAt = performance.now();
}

/** 只接受与当前设备代次 + 当前 measurement revision 匹配的读数快照。 */
function acceptMeasurement(raw: unknown): void {
  if (!isPlainRecord(raw)) return;
  const st = scope.state;
  if (!st || !st.device.known || !st.measurement.known) return;
  if (typeof raw.device_generation !== 'number' || raw.device_generation !== st.device.generation) return;
  if (typeof raw.measurement_revision !== 'number' || raw.measurement_revision !== st.measurement.revision) return;
  if (typeof raw.source === 'string' && raw.source !== st.device.source) return;
  const fitted = normalizeFitted(raw);
  if (!fitted) return;
  if (
    fitted.device_generation !== st.device.generation ||
    fitted.measurement_revision !== st.measurement.revision ||
    fitted.source !== st.device.source
  ) {
    return;
  }
  scope.liveMeasurement = fitted;
  scope.liveMeasurementReceivedAt = performance.now();
}

function scheduleReconnect(): void {
  if (reconnectTimer !== null) return;
  const delay = Math.min(8000, 750 * 2 ** Math.min(scope.wsRetryCount - 1, 4));
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectStream();
  }, Math.max(300, delay));
}

/**
 * （重新）建立波形流。切换可见通道时先关闭旧连接，再用新 channels 重连。
 * 连接只承载显示数据；重连不会重放任何写命令。
 */
export function connectStream(options: { resetRetry?: boolean } = {}): void {
  const seq = ++socketSeq;
  clearReconnectTimer();
  if (socket) {
    const old = socket;
    socket = null;
    old.onopen = null;
    old.onmessage = null;
    old.onerror = null;
    old.onclose = null;
    try {
      old.close();
    } catch {
      /* 旧连接关闭失败不影响新连接 */
    }
  }
  if (options.resetRetry === true) scope.wsRetryCount = 0;
  scope.wsStatus = scope.wsRetryCount > 0 ? 'reconnecting' : 'connecting';
  if (options.resetRetry === true) scope.wsError = null;

  let ws: WebSocket;
  try {
    ws = new WebSocket(buildStreamUrl(scope.selectedChannels));
  } catch (error) {
    scope.wsError = `无法创建 WebSocket 连接：${errorMessage(error)}`;
    scope.wsRetryCount += 1;
    scope.wsStatus = 'reconnecting';
    scheduleReconnect();
    return;
  }
  socket = ws;

  ws.onopen = () => {
    if (seq !== socketSeq) return;
    scope.wsStatus = 'open';
    scope.wsError = null;
    scope.wsRetryCount = 0;
    scope.wsConnectedAt = Date.now();
  };
  ws.onmessage = (event: MessageEvent) => {
    if (seq !== socketSeq) return;
    handleWsMessage(event.data);
  };
  ws.onerror = () => {
    if (seq !== socketSeq) return;
    if (!scope.wsError) scope.wsError = 'WebSocket 连接异常';
  };
  ws.onclose = (event: CloseEvent) => {
    if (seq !== socketSeq) return;
    socket = null;
    clearWaveform();
    const reason = typeof event.reason === 'string' ? event.reason.trim() : '';
    if (event.code === 1008) {
      // 参数/会话被服务端拒绝：不自动循环重连，等待用户调整通道或手动重连。
      scope.wsStatus = 'closed';
      scope.wsError =
        scope.wsError ||
        `波形流被服务端拒绝${reason ? `：${reason}` : '（会话或订阅参数无效，请刷新页面或调整通道后重试）'}`;
      return;
    }
    scope.wsRetryCount += 1;
    scope.wsStatus = 'reconnecting';
    if (!scope.wsError) {
      scope.wsError = `波形连接断开（代码 ${event.code}${reason ? `：${reason}` : ''}），正在自动重连…`;
    }
    scheduleReconnect();
  };
}

/** 手动重连（例如服务端以 1008 拒绝后）。 */
export function reconnectStream(): void {
  connectStream({ resetRetry: true });
}

/** 切换可见通道：最多 4 路、至少保留 1 路；变化后立即用新参数重连。 */
export function toggleChannel(channel: number): boolean {
  if (!Number.isInteger(channel) || channel < 0 || channel > 15) return false;
  const selected = scope.selectedChannels.slice();
  const index = selected.indexOf(channel);
  if (index >= 0) {
    if (selected.length <= 1) return false;
    selected.splice(index, 1);
  } else {
    if (selected.length >= MAX_VISIBLE_CHANNELS) return false;
    selected.push(channel);
  }
  selected.sort((a, b) => a - b);
  if (selected.join(',') === scope.selectedChannels.join(',')) return false;
  scope.selectedChannels = selected;
  clearWaveform();
  connectStream({ resetRetry: true });
  return true;
}

/* ── 写请求结果分类与操作 ─────────────────────────────── */

let localRequestSeq = 0;
function nextLocalRequestId(prefix: string): string {
  localRequestSeq += 1;
  return `${prefix}-${Date.now().toString(36)}-${localRequestSeq}`;
}

type WriteKind = 'applied' | 'failed' | 'unknown';

interface ClassifiedWrite {
  kind: WriteKind;
  outcome: string;
  message: string;
  requestId: string | null;
  changeId: number | null;
  errorCode: string | null;
  httpStatus: number | null;
  revision: number | null;
}

const CLIENT_REJECT_STATUSES = [400, 401, 403, 404, 405, 409, 413, 415, 422];

function classifyWriteResult(res: HttpResult, label: string): ClassifiedWrite {
  const data = res.data;
  const outcomeRaw = data && typeof data.outcome === 'string' ? data.outcome : null;
  const requestId = data && typeof data.request_id === 'string' ? data.request_id : null;
  const changeId =
    data && typeof data.change_id === 'number' && Number.isFinite(data.change_id) ? data.change_id : null;
  const errorCode =
    data && typeof data.error_code === 'string'
      ? data.error_code
      : data && typeof data.code === 'string'
        ? data.code
        : null;
  const status = res.httpStatus;
  const detail = res.message || '';
  let revision: number | null = null;
  if (data && isPlainRecord(data.status)) {
    const rev = (data.status as Record<string, unknown>).revision;
    if (typeof rev === 'number' && Number.isFinite(rev)) revision = rev;
  }
  const base = {
    outcome: outcomeRaw ?? '',
    message: '',
    requestId,
    changeId,
    errorCode,
    httpStatus: status,
    revision,
  };
  const authHint =
    status === 403
      ? '（本地会话凭据可能缺失或已失效：请刷新通过服务根路径打开的页面以重新获取 scope_session）'
      : '';

  if (res.networkError || res.timedOut) {
    return {
      ...base,
      kind: 'unknown',
      outcome: outcomeRaw ?? 'unknown',
      message: `${label}结果未知，已重读状态。${
        res.timedOut ? '客户端等待超时，请求可能已在服务端执行' : '网络异常，未收到响应'
      }；未自动重试写请求。`,
    };
  }

  if (res.parseError || data === null) {
    if (status !== null && CLIENT_REJECT_STATUSES.includes(status)) {
      return {
        ...base,
        kind: 'failed',
        outcome: outcomeRaw ?? 'rejected',
        message: `${label}被拒绝：${detail || `HTTP ${status}`}${authHint}`,
      };
    }
    return {
      ...base,
      kind: 'unknown',
      outcome: outcomeRaw ?? 'unknown',
      message: `${label}结果未知，已重读状态。响应无法解析或缺少结果（HTTP ${status ?? '—'}）；未自动重试写请求。`,
    };
  }

  if (status !== null && status >= 200 && status < 300) {
    if (data.ok === true && outcomeRaw === 'applied') {
      return { ...base, kind: 'applied', outcome: 'applied', message: detail || `${label}已应用。` };
    }
    if (outcomeRaw && outcomeRaw !== 'unknown') {
      return {
        ...base,
        kind: 'failed',
        outcome: outcomeRaw,
        message: `${label}未生效（outcome：${outcomeRaw}）：${detail || '服务返回未应用结果'}`,
      };
    }
    return {
      ...base,
      kind: 'unknown',
      outcome: outcomeRaw ?? 'unknown',
      message: `${label}结果未知，已重读状态。服务响应未给出明确 outcome；未自动重试写请求。`,
    };
  }

  if (status === 504) {
    return {
      ...base,
      kind: 'unknown',
      outcome: outcomeRaw ?? 'unknown',
      message: `${label}结果未知，已重读状态。${detail || '服务端等待结果超时'}；未自动重试写请求。`,
    };
  }
  if (status !== null && status >= 400 && status < 500 && status !== 408 && status !== 429) {
    return {
      ...base,
      kind: 'failed',
      outcome: outcomeRaw ?? 'rejected',
      message: `${label}被拒绝（outcome：${outcomeRaw ?? 'rejected'}）：${detail || `HTTP ${status}`}${authHint}`,
    };
  }
  if (outcomeRaw && outcomeRaw !== 'unknown') {
    return {
      ...base,
      kind: 'failed',
      outcome: outcomeRaw,
      message: `${label}未生效（outcome：${outcomeRaw}）：${detail || '服务返回未应用结果'}`,
    };
  }
  return {
    ...base,
    kind: 'unknown',
    outcome: outcomeRaw ?? 'unknown',
    message: `${label}结果未知，已重读状态。服务端返回 HTTP ${status ?? '—'}，未确认命令是否执行；未自动重试写请求。`,
  };
}

/** 显式“应用设备配置”：只发送完整 7+10 字段；成功需 ok:true 且 outcome=applied。 */
export async function applyDevice(): Promise<void> {
  if (scope.deviceFeedback.phase === 'pending') return;
  if (!scope.draftsReady) return;
  const validation = deviceValidation.value;
  if (!validation.ok || !validation.payload) {
    scope.deviceFeedback = {
      ...idleCommand(),
      phase: 'failed',
      message: `设备草稿校验未通过，未发送请求：${validation.errors.join(' ')}`,
    };
    return;
  }
  const payload = validation.payload;
  const signature = JSON.stringify(payload);
  const localRequestId = nextLocalRequestId('device');
  scope.deviceFeedback = {
    ...idleCommand(),
    phase: 'pending',
    localRequestId,
    message: '已提交设备配置，等待应用结果…',
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.postDeviceApply(payload);
  const classified = classifyWriteResult(res, '应用设备配置');

  if (classified.kind === 'applied') {
    const refreshed = await refreshState();
    scope.deviceFeedback = {
      phase: 'applied',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: 'applied',
      message: refreshed
        ? classified.message
        : `${classified.message}（状态刷新失败，等待 WebSocket 更新）`,
      errorCode: null,
      httpStatus: classified.httpStatus,
    };
    scope.lastAppliedDeviceSignature = signature;
  } else if (classified.kind === 'failed') {
    await refreshState();
    scope.deviceFeedback = {
      phase: 'failed',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: classified.outcome || 'rejected',
      message: classified.message,
      errorCode: classified.errorCode,
      httpStatus: classified.httpStatus,
    };
  } else {
    await refreshState();
    scope.deviceFeedback = {
      phase: 'unknown',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: classified.outcome || 'unknown',
      message: classified.message,
      errorCode: classified.errorCode,
      httpStatus: classified.httpStatus,
    };
  }
  scope.hasSessionCookie = api.readSessionToken() !== null;
}

/** 显式“提交测量”：发送完整 specs 快照（可为空数组清空）；只含 11 个 MeasurementSpec 字段。 */
export async function submitMeasurements(): Promise<void> {
  if (scope.measurementFeedback.phase === 'pending') return;
  if (!scope.draftsReady) return;
  const validation = measurementValidation.value;
  if (!validation.ok) {
    scope.measurementFeedback = {
      ...idleCommand(),
      phase: 'failed',
      message: `测量草稿校验未通过，未发送请求：${validation.errors.join(' ')}`,
    };
    return;
  }
  const specs = validation.specs.map((spec) => normalizeSpec(spec));
  const payload = { specs };
  const localRequestId = nextLocalRequestId('measure');
  scope.measurementFeedback = {
    ...idleCommand(),
    phase: 'pending',
    localRequestId,
    message: '已提交测量快照，等待生效结果…',
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.putMeasurements(payload);
  const classified = classifyWriteResult(res, '提交测量');

  if (classified.kind === 'applied') {
    const refreshed = await refreshState();
    scope.measurementFeedback = {
      phase: 'applied',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: 'applied',
      message: refreshed
        ? classified.message
        : `${classified.message}（状态刷新失败，等待 WebSocket 更新）`,
      errorCode: null,
      httpStatus: classified.httpStatus,
      revision: classified.revision,
    };
  } else if (classified.kind === 'failed') {
    await refreshState();
    scope.measurementFeedback = {
      phase: 'failed',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: classified.outcome || 'rejected',
      message: classified.message,
      errorCode: classified.errorCode,
      httpStatus: classified.httpStatus,
      revision: classified.revision,
    };
  } else {
    await refreshState();
    scope.measurementFeedback = {
      phase: 'unknown',
      localRequestId,
      requestId: classified.requestId,
      changeId: classified.changeId,
      outcome: classified.outcome || 'unknown',
      message: classified.message,
      errorCode: classified.errorCode,
      httpStatus: classified.httpStatus,
      revision: classified.revision,
    };
  }
  scope.hasSessionCookie = api.readSessionToken() !== null;
}

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map((entry) => canonicalJson(entry)).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`)
      .join(',')}}`;
  }
  return JSON.stringify(value);
}

/**
 * 显式“保存配置草稿”：PUT /api/config {config: 完整文档}。
 *  - 成功只表示草稿已保存，不代表已应用；
 *  - 4xx 明确拒绝显示失败；网络/5xx/未知结果只读回查是否已持久化，不自动重试写入；
 *  - 回查时保留当前草稿，不覆盖未保存编辑。
 */
export async function saveConfig(): Promise<void> {
  if (scope.configFeedback.phase === 'pending') return;
  if (!scope.draftsReady || scope.configLoading) return;
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message: '尚未成功读取配置，无法保存草稿（避免覆盖未知的现有配置）。请先点击“重新读取配置”。',
      source: null,
      errorCode: null,
      httpStatus: null,
    };
    return;
  }
  const dVal = deviceValidation.value;
  const mVal = measurementValidation.value;
  if (!dVal.ok || !dVal.payload || dVal.duration === null || !mVal.ok) {
    const errors = [...dVal.errors, ...mVal.errors];
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message: `草稿校验未通过，未保存：${errors.join(' ')}`,
      source: null,
      errorCode: null,
      httpStatus: null,
    };
    return;
  }
  const doc = buildConfigDoc(scope.rawConfig, scope.measurementDraft, dVal.payload, dVal.duration);
  const localRequestId = nextLocalRequestId('config');
  scope.configFeedback = {
    phase: 'pending',
    localRequestId,
    message: '正在保存配置草稿（仅保存，不应用到设备/测量/反馈）…',
    source: null,
    errorCode: null,
    httpStatus: null,
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.putConfig({ config: doc });
  const data = res.data;
  const status = res.httpStatus;

  if (res.ok && data && data.ok === true && isPlainRecord(data.config)) {
    scope.rawConfig = cloneJson(data.config as JsonObject);
    scope.configSource = typeof data.source === 'string' ? data.source : 'user';
    if (typeof data.feedback_source === 'string') scope.feedbackSource = data.feedback_source;
    scope.configLoadedAt = Date.now();
    scope.configLoadedOnce = true;
    scope.configError = null;
    scope.configFeedback = {
      phase: 'saved',
      localRequestId,
      message:
        '草稿已保存到用户配置（仅保存草稿，未应用到设备、测量或反馈）。可点击“重新读取配置”确认。',
      source: scope.configSource,
      errorCode: null,
      httpStatus: status,
    };
    return;
  }

  const errorCode =
    data && typeof data.error_code === 'string'
      ? data.error_code
      : data && typeof data.code === 'string'
        ? data.code
        : null;
  const detail = res.message || '';
  const authHint =
    status === 403
      ? '（本地会话凭据可能缺失或已失效：请刷新通过服务根路径打开的页面以重新获取 scope_session）'
      : '';

  // 服务端明确给出“未保存”错误码（参数/写入失败且旧配置保持不变）时，是已知失败而非未知结果。
  const KNOWN_CONFIG_FAILURE_CODES = [
    'config_invalid',
    'config_write_failed',
    'config_read_failed',
    'invalid_request',
    'invalid_json',
    'payload_too_large',
    'forbidden',
    'not_found',
    'method_not_allowed',
  ];
  const knownFailureByCode = errorCode !== null && KNOWN_CONFIG_FAILURE_CODES.includes(errorCode);

  if (
    (status !== null && status >= 400 && status < 500 && status !== 408 && status !== 429) ||
    knownFailureByCode
  ) {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId,
      message: `保存失败（HTTP ${status ?? '—'}）：${detail || '服务拒绝该配置草稿'}${authHint}`,
      source: null,
      errorCode,
      httpStatus: status,
    };
    return;
  }

  // 未知结果：不自动重试写入；只读回查当前存储内容（保留草稿）。
  const check = await fetchAndApplyConfig(true);
  if (check.ok && check.data) {
    const same = canonicalJson(check.data.config) === canonicalJson(doc);
    if (same) {
      scope.configFeedback = {
        phase: 'saved',
        localRequestId,
        message:
          '未收到明确保存回执，但已重新读取配置并确认内容已持久化：草稿已保存到用户配置（未应用到设备、测量或反馈）。',
        source: check.data.source,
        errorCode,
        httpStatus: status,
      };
    } else {
      scope.configFeedback = {
        phase: 'unknown',
        localRequestId,
        message: `保存结果未知：已重新读取配置（当前存储来源：${check.data.source}），但存储内容与本次草稿不一致。草稿保留，未自动重试保存。`,
        source: check.data.source,
        errorCode,
        httpStatus: status,
      };
    }
  } else {
    scope.configFeedback = {
      phase: 'unknown',
      localRequestId,
      message: `保存结果未知：未收到明确回执（${detail || `HTTP ${status ?? '—'}`}），且重新读取配置失败（${check.message}）。草稿保留，未自动重试保存；请检查连接后手动重读。`,
      source: null,
      errorCode,
      httpStatus: status,
    };
  }
}

/* ── 测量草稿编辑动作（只改本地草稿，不发写请求） ───────── */

export function addMeasurementRow(): boolean {
  if (scope.measurementFeedback.phase === 'pending') return false;
  if (scope.measurementDraft.length >= MAX_MEASUREMENT_ROWS) return false;
  const preferred = scope.selectedChannels.length ? scope.selectedChannels[0] : 0;
  const row = createMeasurementRow(scope.measurementDraft, preferred);
  scope.measurementDraft.push(row);
  return true;
}

export function removeMeasurementRow(key: string): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  const index = scope.measurementDraft.findIndex((row) => row.key === key);
  if (index >= 0) scope.measurementDraft.splice(index, 1);
}

/** 清空草稿列表（不会立即生效；需再点击“提交测量”发送空数组清空已生效测量）。 */
export function clearMeasurementDraft(): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  scope.measurementDraft.splice(0, scope.measurementDraft.length);
}

/** 把当前已生效测量复制为草稿（纯本地操作，不发送请求）。 */
export function loadActiveMeasurementsIntoDraft(): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  const st = scope.state;
  if (!st || !st.measurement.known) return;
  scope.measurementDraft = measurementDraftFromConfig({
    measurements: st.measurement.specs as unknown as JsonObject[],
  });
}

/* ── 初始化 / 清理 ────────────────────────────────────── */

export function disposeStream(): void {
  socketSeq += 1;
  clearReconnectTimer();
  if (socket) {
    const old = socket;
    socket = null;
    old.onopen = null;
    old.onmessage = null;
    old.onerror = null;
    old.onclose = null;
    try {
      old.close();
    } catch {
      /* ignore */
    }
  }
  scope.wsStatus = 'idle';
}

function startClock(): void {
  if (clockTimer !== null) return;
  clockTimer = window.setInterval(() => {
    scope.nowPerf = performance.now();
  }, 500);
}

let initPromise: Promise<void> | null = null;

/**
 * 启动顺序：先并行 GET /api/state 与 GET /api/config（只读），再建立 WS。
 * 不发送任何写请求，不自动应用配置，不自动恢复反馈。
 */
export function init(): Promise<void> {
  if (initPromise) return initPromise;
  initPromise = (async () => {
    scope.bootStarted = true;
    scope.draftsReady = false;
    await Promise.allSettled([
      refreshState(),
      (async () => {
        const result = await fetchAndApplyConfig(false);
        if (!result.ok) scope.configError = `读取配置失败：${result.message}`;
      })(),
    ]);
    scope.draftsReady = true;
    scope.bootDone = true;
    scope.hasSessionCookie = api.readSessionToken() !== null;
    startClock();
    connectStream({ resetRetry: true });
  })();
  return initPromise;
}
