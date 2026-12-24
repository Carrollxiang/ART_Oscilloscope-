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

import { computed, reactive, ref, shallowReactive, watch } from 'vue';
import * as api from './api';
import { WatchHistory } from './watchHistory';
import {
  asRecord,
  buildConfigDoc,
  canonicalSpec,
  cloneJson,
  createMeasurementRow,
  deviceDraftFromConfig,
  devicePayloadSignature,
  isPlainRecord,
  isRatioFeature,
  MAX_MEASUREMENT_ROWS,
  makeDefaultDeviceDraft,
  measurementDraftFromConfig,
  normalizeSpec,
  specsSignature,
  validateDeviceDraft,
  validateMeasurementDraft,
  type DeviceDraft,
  type DeviceValidation,
  type MeasurementFeature,
  type MeasurementDraftRow,
  type MeasurementValidation,
} from './drafts';
import { channelColor, errorMessage, formatClock, type Tone } from './format';
import type {
  ApplyDevicePayload,
  ActiveConfigDto,
  ConfigResponse,
  DeviceStatusDto,
  FeedbackEditWorkerDto,
  FeedbackLiveWorkerDto,
  FeedbackStateDto,
  FittedSnapshotDto,
  HttpResult,
  JsonObject,
  MeasurementSpecDto,
  MeasurementStateDto,
  PidConfigDto,
  PlateauQualityDto,
  RestoreStateDto,
  StateDto,
  TargetDto,
  WaveformChannelDto,
  WaveformData,
} from './types';

export const MAX_VISIBLE_CHANNELS = 4;
/** 每路可见通道的显示点预算；WS 的 `points` 是共享总预算，故按通道数相乘发送。 */
export const STREAM_POINTS_PER_CHANNEL = 3000;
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
  /** canceled：用户在“另存为”对话框取消，未写入任何文件。 */
  phase: 'idle' | 'pending' | 'saved' | 'reloaded' | 'failed' | 'unknown' | 'canceled';
  localRequestId: string | null;
  message: string;
  source: string | null;
  errorCode: string | null;
  httpStatus: number | null;
}

/* ── 从本机文件加载并应用配置 ─────────────────────────── */

/** 文件导入的总体阶段；设备与测量/反馈的逐项回执仍以 deviceFeedback / restoreFeedback 为准。 */
export type ConfigImportPhase =
  | 'idle'
  | 'reading'
  | 'validating'
  | 'applying_device'
  | 'applying_restore'
  | 'applied'
  | 'partial'
  | 'failed'
  | 'unknown';

export interface ConfigImportFeedback {
  phase: ConfigImportPhase;
  fileName: string;
  message: string;
}

/* ── 第二阶段模型 ─────────────────────────────────────── */

/** 设备“测试硬件通讯”的独立回执（不与 apply / retry 混淆）。 */
export interface DeviceTestFeedback {
  phase: 'idle' | 'pending' | 'passed' | 'failed' | 'unknown';
  localRequestId: string | null;
  requestId: string | null;
  changeId: number | null;
  outcome: string | null;
  message: string;
  errorCode: string | null;
  httpStatus: number | null;
}

/** 设备“人工重试连接”的独立回执（使用最近生效配置，不读草稿）。 */
export interface DeviceRetryFeedback {
  phase: 'idle' | 'pending' | 'accepted' | 'failed' | 'unknown';
  localRequestId: string | null;
  requestId: string | null;
  changeId: number | null;
  outcome: string | null;
  message: string;
  errorCode: string | null;
  httpStatus: number | null;
}

/** 设备故障提醒（每 incident_id 只追加一次，不随状态刷新/新帧重复刷屏）。 */
export interface FaultAlert {
  key: string;
  incidentId: string;
  message: string;
  recoveryAttempt: number;
  firstSeenAt: number;
  state: string;
}

/** 平台告警（plateau_quality.exceeded，按 tag 30 秒内去重；只属于当前 generation+revision）。 */
export interface PlateauAlert {
  tag: string;
  mean: number | null;
  vpp: number | null;
  limit: number | null;
  sampleCount: number | null;
  startMs: number | null;
  endMs: number | null;
  generation: number;
  revision: number;
  sequenceNum: number;
  at: number;
}

/** 趋势曲线：每 tag 环形缓冲（最多 3600 点），只保存当前有效身份帧的有限值。 */
export interface TrendPoint {
  /** 浏览器本地接收时间（performance.now()，仅用于显示相对时间轴）。 */
  t: number;
  v: number;
  seq: number;
}

export interface TrendSeries {
  tag: string;
  specSignature: string;
  tagVersion: number;
  feature: string;
  channel: number;
  color: string;
  points: TrendPoint[];
  lastSeq: number;
}

export type FeedbackCommandPhase = 'idle' | 'pending' | 'ok' | 'failed' | 'unknown';

/** applyFeedbackEdit 组合写入的阶段结果（结构化，供回执区分 PID 已确认后的目标状态）。 */
export type FeedbackEditStageStatus =
  | 'not_requested'
  | 'not_submitted'
  | 'confirmed'
  | 'rejected'
  | 'unknown';

export interface FeedbackEditProgress {
  pid: FeedbackEditStageStatus;
  target: FeedbackEditStageStatus;
}

export interface FeedbackCommandFeedback {
  phase: FeedbackCommandPhase;
  action: string;
  workerId: string;
  message: string;
  requestId: string | null;
  changeId: number | null;
  errorCode: string | null;
  httpStatus: number | null;
  editProgress: FeedbackEditProgress | null;
}

export interface FeedbackCommandOutcome {
  phase: 'ok' | 'failed' | 'unknown';
  action: string;
  workerId: string;
  message: string;
  errorCode: string | null;
  httpStatus: number | null;
  requestId: string | null;
  changeId: number | null;
}

/** “应用当前草稿的测量与反馈”的回执。 */
export interface ConfigRestoreFeedback {
  phase: 'idle' | 'pending' | 'applied' | 'partial' | 'failed' | 'cancelled' | 'unknown';
  localRequestId: string | null;
  restoreId: number | null;
  outcome: string;
  message: string;
  measurementRevision: number | null;
  measurementApplied: boolean | null;
  feedbackOk: boolean | null;
  errorCode: string | null;
  httpStatus: number | null;
}

function idleDeviceTestFeedback(): DeviceTestFeedback {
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

function idleDeviceRetryFeedback(): DeviceRetryFeedback {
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

function idleFeedbackCommand(): FeedbackCommandFeedback {
  return {
    phase: 'idle',
    action: '',
    workerId: '',
    message: '',
    requestId: null,
    changeId: null,
    errorCode: null,
    httpStatus: null,
    editProgress: null,
  };
}

function idleConfigRestoreFeedback(): ConfigRestoreFeedback {
  return {
    phase: 'idle',
    localRequestId: null,
    restoreId: null,
    outcome: '',
    message: '',
    measurementRevision: null,
    measurementApplied: null,
    feedbackOk: null,
    errorCode: null,
    httpStatus: null,
  };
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

function idleConfigImport(): ConfigImportFeedback {
  return { phase: 'idle', fileName: '', message: '' };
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
  configImport: ConfigImportFeedback;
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
  /* ── 第二阶段：设备 test/retry、故障、选择/窗口、告警、反馈、恢复 ── */
  deviceTestFeedback: DeviceTestFeedback;
  deviceRetryFeedback: DeviceRetryFeedback;
  faultAlerts: FaultAlert[];
  selectedMeasurementTag: string | null;
  selectionOrigin: 'active' | 'draft';
  windowEditUnlocked: boolean;
  waveformView: { tMin: number; tMax: number } | null;
  preSelectionChannels: number[] | null;
  plateauAlerts: PlateauAlert[];
  feedbackEdit: {
    loading: boolean;
    loadedOnce: boolean;
    loaded: boolean;
    error: string | null;
    workers: FeedbackEditWorkerDto[];
    fetchedAt: number | null;
  };
  feedbackCommand: FeedbackCommandFeedback;
  restoreFeedback: ConfigRestoreFeedback;
  restorePollActive: boolean;
  restorePollAttempts: number;
  restorePollExhausted: boolean;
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
  configImport: idleConfigImport(),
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
  deviceTestFeedback: idleDeviceTestFeedback(),
  deviceRetryFeedback: idleDeviceRetryFeedback(),
  faultAlerts: [],
  selectedMeasurementTag: null,
  selectionOrigin: 'active',
  windowEditUnlocked: false,
  waveformView: null,
  preSelectionChannels: null,
  plateauAlerts: [],
  feedbackEdit: {
    loading: false,
    loadedOnce: false,
    loaded: false,
    error: null,
    workers: [],
    fetchedAt: null,
  },
  feedbackCommand: idleFeedbackCommand(),
  restoreFeedback: idleConfigRestoreFeedback(),
  restorePollActive: false,
  restorePollAttempts: 0,
  restorePollExhausted: false,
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

export const PID_CONFIG_FIELDS: ReadonlyArray<keyof PidConfigDto> = [
  'preset_value',
  'kp',
  'ki',
  'kd',
  'i_limit',
  'output_limit',
  'window_size',
  'deadband',
  'max_error_ratio',
  'trend_window',
];

/** PidConfig 默认值（与 scope.runtime.pid_controller.PidConfig 字段默认对齐，仅用于缺失占位）。 */
export const DEFAULT_PID_CONFIG: PidConfigDto = {
  preset_value: 3.3,
  kp: 0.03,
  ki: 0,
  kd: 0,
  i_limit: 0.1,
  output_limit: 0.1,
  window_size: 10,
  deadband: 0,
  max_error_ratio: 0.3,
  trend_window: 5,
};

export function normalizePidConfig(raw: unknown): PidConfigDto {
  const r = asRecord(raw);
  return {
    preset_value: finiteOr(r.preset_value, DEFAULT_PID_CONFIG.preset_value),
    kp: finiteOr(r.kp, DEFAULT_PID_CONFIG.kp),
    ki: finiteOr(r.ki, DEFAULT_PID_CONFIG.ki),
    kd: finiteOr(r.kd, DEFAULT_PID_CONFIG.kd),
    i_limit: finiteOr(r.i_limit, DEFAULT_PID_CONFIG.i_limit),
    output_limit: finiteOr(r.output_limit, DEFAULT_PID_CONFIG.output_limit),
    window_size: finiteOr(r.window_size, DEFAULT_PID_CONFIG.window_size),
    deadband: finiteOr(r.deadband, DEFAULT_PID_CONFIG.deadband),
    max_error_ratio: finiteOr(r.max_error_ratio, DEFAULT_PID_CONFIG.max_error_ratio),
    trend_window: finiteOr(r.trend_window, DEFAULT_PID_CONFIG.trend_window),
  };
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

const TARGET_TYPES = ['Ad9910Target', 'RtmqTarget', 'DACTarget'] as const;

/** 规范化 target_to_dict 结果；未知/损坏类型不伪造成某个目标，返回 null。 */
export function normalizeTarget(raw: unknown): TargetDto | null {
  if (!isPlainRecord(raw)) return null;
  const type = raw.type;
  if (typeof type !== 'string' || !(TARGET_TYPES as readonly string[]).includes(type)) return null;
  const ip = typeof raw.ip === 'string' ? raw.ip : '';
  if (type === 'Ad9910Target') {
    return {
      type: 'Ad9910Target',
      ip,
      port: finiteOr(raw.port, 3251),
      device_id: finiteOr(raw.device_id, 0),
      profile: finiteOr(raw.profile, 0),
    };
  }
  if (type === 'RtmqTarget') {
    return {
      type: 'RtmqTarget',
      ip,
      port: finiteOr(raw.port, 18861),
      card_index: finiteOr(raw.card_index, 0),
      sbg_channel: finiteOr(raw.sbg_channel, 0),
    };
  }
  return {
    type: 'DACTarget',
    ip,
    port: finiteOr(raw.port, 18863),
    scale: finiteOr(raw.scale, 1),
  };
}

function normalizeLiveWorker(raw: unknown): FeedbackLiveWorkerDto | null {
  if (!isPlainRecord(raw)) return null;
  const workerId = typeof raw.worker_id === 'string' ? raw.worker_id : '';
  if (!workerId) return null;
  return {
    worker_id: workerId,
    status: typeof raw.status === 'string' ? raw.status : 'unknown',
    measurement_key: typeof raw.measurement_key === 'string' ? raw.measurement_key : '',
    last_value: numberOrNull(raw.last_value),
    last_error: numberOrNull(raw.last_error),
    errors_std: finiteOr(raw.errors_std, 0),
    errors_count: finiteOr(raw.errors_count, 0),
    frames_processed: finiteOr(raw.frames_processed, 0),
    preset_value: finiteOr(raw.preset_value, 0),
    deadband: finiteOr(raw.deadband, 0),
    kp: finiteOr(raw.kp, 0),
    ki: finiteOr(raw.ki, 0),
    kd: finiteOr(raw.kd, 0),
    output_limit: finiteOr(raw.output_limit, 0),
    i_limit: finiteOr(raw.i_limit, 0),
    window_size: finiteOr(raw.window_size, 0),
    max_error_ratio: finiteOr(raw.max_error_ratio, 0),
    trend_window: finiteOr(raw.trend_window, 0),
    chain_type: typeof raw.chain_type === 'string' ? raw.chain_type : '',
    target_info: typeof raw.target_info === 'string' ? raw.target_info : '',
    sender_error: typeof raw.sender_error === 'string' ? raw.sender_error : '',
    stop_reason: typeof raw.stop_reason === 'string' ? raw.stop_reason : '',
    frames_skipped: finiteOr(raw.frames_skipped, 0),
    frames_coalesced: finiteOr(raw.frames_coalesced, 0),
    pid_revision: finiteOr(raw.pid_revision, 0),
  };
}

function normalizeFeedback(raw: unknown): FeedbackStateDto {
  const r = asRecord(raw);
  if (r.known !== true) return { known: false };
  const workers = (Array.isArray(r.workers) ? r.workers : [])
    .map(normalizeLiveWorker)
    .filter((worker): worker is FeedbackLiveWorkerDto => worker !== null);
  return {
    known: true,
    running_count: finiteOr(r.running_count, 0),
    total_count: finiteOr(r.total_count, 0),
    workers,
  };
}

function idleRestore(): RestoreStateDto {
  return {
    known: false,
    restore_id: 0,
    source: 'none',
    phase: 'idle',
    outcome: '',
    message: '',
    measurement_revision: null,
  };
}

function normalizeRestore(raw: unknown): RestoreStateDto {
  const r = asRecord(raw);
  if (r.known !== true) return idleRestore();
  return {
    known: true,
    restore_id: finiteOr(r.restore_id, 0),
    source: typeof r.source === 'string' ? r.source : 'none',
    phase: typeof r.phase === 'string' ? r.phase : 'idle',
    outcome: typeof r.outcome === 'string' ? r.outcome : '',
    message: typeof r.message === 'string' ? r.message : '',
    measurement_revision: numberOrNull(r.measurement_revision),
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
    restore: normalizeRestore(raw.restore),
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
  scope.waveformView = null;
}

function clearWaveform(): void {
  scope.waveform = null;
  scope.waveformReceivedAt = null;
}

/* ── 趋势缓冲（非深度响应式；以 trendRevision 触发重绘） ── */

export const TREND_CAPACITY = 3600;
export const TREND_DISPLAY_POINTS = 600;
export const RATIO_TREND_COLOR = '#e8eef6';

const trendMap = new Map<string, TrendSeries>();
// 只响应任务增删与测量换版。秒槽保持普通数值数组，曲线按显示时钟重绘。
const watchHistories = shallowReactive(new Map<string, WatchHistory>());

export function trendFor(tag: string): TrendSeries | undefined {
  void trendRevision.value;
  return trendMap.get(tag);
}

export function historyFor(workerId: string): WatchHistory | undefined {
  return watchHistories.get(workerId);
}

/** 只关联服务端生效订阅。无关测量改版保留历史，改绑、移除或同名重建测量时清除。 */
function syncWatchHistories(next: StateDto): void {
  if (!next.feedback.known || !next.measurement.known || !next.device.known) {
    for (const history of watchHistories.values()) history.interrupt();
    return;
  }
  const tags = new Set(next.measurement.specs.map(spec => spec.tag));
  const liveIds = new Set<string>();
  for (const worker of next.feedback.workers ?? []) {
    const id = worker.worker_id;
    const tag = worker.measurement_key;
    if (!tags.has(tag)) continue;
    liveIds.add(id);
    const version = next.measurement.tag_versions[tag] ?? 0;
    let history = watchHistories.get(id);
    if (!history || history.tag !== tag || history.version !== version) {
      history = new WatchHistory(tag, version);
      watchHistories.set(id, history);
    }
    history.setTarget(worker.preset_value);
  }
  for (const id of watchHistories.keys()) {
    if (!liveIds.has(id)) watchHistories.delete(id);
  }
}
export const trendRevision = ref(0);

function bumpTrend(): void {
  trendRevision.value += 1;
}

/** 读取当前趋势曲线（读取 trendRevision 以建立响应依赖）。 */
export function trendSeriesList(): TrendSeries[] {
  void trendRevision.value;
  return [...trendMap.values()];
}

function specSignatureFor(spec: MeasurementSpecDto): string {
  return JSON.stringify(canonicalSpec(spec));
}

function clearTrends(): void {
  watchHistories.clear();
  if (trendMap.size === 0) return;
  trendMap.clear();
  bumpTrend();
}

/**
 * 测量 revision 变化：保留未改定义 tag 的历史，移除被删除/改定义的 tag 曲线。
 * 被保留的曲线重置 lastSeq，使新 revision 的第一帧可被记录。
 */
function pruneTrends(measurement: MeasurementStateDto): void {
  const byTag = new Map(measurement.specs.map((spec) => [spec.tag, spec]));
  let changed = false;
  for (const [tag, series] of [...trendMap.entries()]) {
    const spec = byTag.get(tag);
    if (!spec || specSignatureFor(spec) !== series.specSignature ||
      (measurement.tag_versions[tag] ?? 0) !== series.tagVersion) {
      trendMap.delete(tag);
      changed = true;
    } else if (series.lastSeq !== -1) {
      series.lastSeq = -1;
      changed = true;
    }
  }
  if (changed) bumpTrend();
}

/**
 * 只记录与当前设备代次+来源+测量 revision 匹配、且为当前测量规格的有限读数。
 * 以帧号去重；每 tag 环形缓冲上限 TREND_CAPACITY。趋势只读显示，不回写任何业务。
 */
function recordTrend(fitted: FittedSnapshotDto): void {
  const st = scope.state;
  if (!st || !st.device.known || !st.measurement.known) return;
  if (
    fitted.device_generation !== st.device.generation ||
    fitted.measurement_revision !== st.measurement.revision ||
    fitted.source !== st.device.source
  ) {
    return;
  }
  let changed = false;
  const received = performance.now();
  const added = new Set<string>();
  for (const spec of st.measurement.specs) {
    const tag = spec.tag;
    const value = fitted.measurements[tag];
    if (typeof value !== 'number' || !Number.isFinite(value)) continue;
    if (fitted.invalid_reasons[tag]) continue;
    let series = trendMap.get(tag);
    // 同一 revision 内定义不变，换版统一由 pruneTrends 校对。
    if (!series) {
      series = {
        tag,
        specSignature: specSignatureFor(spec),
        tagVersion: st.measurement.tag_versions[tag] ?? 0,
        feature: spec.feature,
        channel: spec.channel,
        color: isRatioFeature(spec.feature) ? RATIO_TREND_COLOR : channelColor(spec.channel),
        points: [],
        lastSeq: -1,
      };
      trendMap.set(tag, series);
    }
    if (fitted.sequence_num <= series.lastSeq) continue;
    series.points.push({ t: received, v: value, seq: fitted.sequence_num });
    added.add(tag);
    if (series.points.length > TREND_CAPACITY) {
      series.points.splice(0, series.points.length - TREND_CAPACITY);
    }
    series.lastSeq = fitted.sequence_num;
    changed = true;
  }
  if (st.feedback.known) {
    for (const worker of st.feedback.workers ?? []) {
      const tag = worker.measurement_key;
      const history = watchHistories.get(worker.worker_id);
      if (!history) continue;
      if (fitted.invalid_reasons[tag] && fitted.sequence_num >= (trendMap.get(tag)?.lastSeq ?? -1)) {
        history.interrupt();
        changed = true;
      }
      else if (added.has(tag)) history.append(received, fitted.measurements[tag], worker.preset_value);
    }
  }
  if (changed) bumpTrend();
}

/* ── 平台告警（plateau_quality.exceeded，按 tag 30s 去重，只属于当前身份） ── */

export const PLATEAU_ALERT_DEDUPE_MS = 30000;
const plateauAlertAt = new Map<string, number>();
let plateauIdentity: string | null = null;

function currentIdentityKey(st: StateDto | null): string | null {
  if (!st || !st.device.known || !st.measurement.known) return null;
  return `${st.instance_id}:${st.device.generation}:${st.device.source}:${st.measurement.revision}`;
}

/** 设备代次或测量 revision 变化时，旧快照的告警立即失效（不提醒旧快照）。 */
function syncPlateauIdentity(next: StateDto): void {
  const ident = currentIdentityKey(next);
  if (ident === plateauIdentity) return;
  plateauIdentity = ident;
  plateauAlertAt.clear();
  if (scope.plateauAlerts.length) scope.plateauAlerts.splice(0, scope.plateauAlerts.length);
}

/** 处理“当前配对”快照的平台告警；旧 generation/revision 快照绝不提醒。 */
export function processPlateau(fitted: FittedSnapshotDto): void {
  const st = scope.state;
  const ident = currentIdentityKey(st);
  if (!st || !ident || plateauIdentity !== ident) return;
  if (
    fitted.device_generation !== st.device.generation ||
    fitted.measurement_revision !== st.measurement.revision ||
    fitted.source !== st.device.source
  ) {
    return;
  }
  const now = Date.now();
  for (const [tag, quality] of Object.entries(fitted.plateau_quality)) {
    if (!quality || quality.exceeded !== true) continue;
    const key = `${ident}:${tag}`;
    const last = plateauAlertAt.get(key);
    if (last !== undefined && now - last < PLATEAU_ALERT_DEDUPE_MS) continue;
    plateauAlertAt.set(key, now);
    if (scope.plateauAlerts.length >= 24) scope.plateauAlerts.shift();
    scope.plateauAlerts.push({
      tag,
      mean: numberOrNull(quality.mean),
      vpp: numberOrNull(quality.vpp),
      limit: numberOrNull(quality.limit),
      sampleCount: numberOrNull(quality.sample_count),
      startMs: numberOrNull(quality.start_ms),
      endMs: numberOrNull(quality.end_ms),
      generation: st.device.generation,
      revision: st.measurement.revision,
      sequenceNum: fitted.sequence_num,
      at: now,
    });
  }
}

export function dismissPlateauAlert(tag: string): void {
  const index = scope.plateauAlerts.findIndex((alert) => alert.tag === tag);
  if (index >= 0) scope.plateauAlerts.splice(index, 1);
}

/* ── 设备故障提醒（incident_id 去重；不因状态刷新或新帧重复刷屏） ── */

const faultIncidentKeys = new Set<string>();

function syncFaultAlerts(next: StateDto, prev: StateDto | null): void {
  if (prev && prev.instance_id !== next.instance_id) {
    faultIncidentKeys.clear();
    if (scope.faultAlerts.length) scope.faultAlerts.splice(0, scope.faultAlerts.length);
  }
  // 状态未知不当作恢复：不清理当前故障提醒；仅权威状态明确不再需要关注时收起提醒。
  if (!next.device.known) return;
  if (next.device.requires_attention !== true) {
    if (scope.faultAlerts.length) scope.faultAlerts.splice(0, scope.faultAlerts.length);
    return;
  }
  const incidentId = next.device.incident_id.trim();
  const key = incidentId
    ? `${next.instance_id}:${incidentId}`
    : `${next.instance_id}:message:${next.device.message}`;
  if (faultIncidentKeys.has(key)) return;
  faultIncidentKeys.add(key);
  scope.faultAlerts.unshift({
    key,
    incidentId,
    message: next.device.message,
    recoveryAttempt: next.device.recovery_attempt,
    firstSeenAt: Date.now(),
    state: next.device.state,
  });
  if (scope.faultAlerts.length > 8) scope.faultAlerts.splice(8);
}

export function dismissFaultAlert(key: string): void {
  const index = scope.faultAlerts.findIndex((alert) => alert.key === key);
  if (index >= 0) scope.faultAlerts.splice(index, 1);
}

/* ── 恢复状态有限轮询 ────────────────────────────────── */

export const RESTORE_POLL_MS = 250;
export const RESTORE_POLL_MAX_ATTEMPTS = 60;
let restorePollTimer: number | null = null;
let restorePollRestoreId: number | null = null;
let restorePollAttempts = 0;

function isRestoreApplying(restore: RestoreStateDto | null | undefined): boolean {
  return (
    !!restore &&
    restore.known &&
    (restore.phase === 'applying_measurements' || restore.phase === 'applying_feedback')
  );
}

function scheduleRestorePollTick(): void {
  if (restorePollTimer !== null || typeof window === 'undefined') return;
  restorePollTimer = window.setTimeout(() => {
    void restorePollTick();
  }, RESTORE_POLL_MS);
}

async function restorePollTick(): Promise<void> {
  restorePollTimer = null;
  const restore = scope.state?.restore;
  if (!isRestoreApplying(restore)) {
    scope.restorePollActive = false;
    return;
  }
  if (restorePollAttempts >= RESTORE_POLL_MAX_ATTEMPTS) {
    scope.restorePollExhausted = true;
    scope.restorePollActive = false;
    return;
  }
  restorePollAttempts += 1;
  scope.restorePollAttempts = restorePollAttempts;
  await refreshState();
  const after = scope.state?.restore;
  if (isRestoreApplying(after) && restorePollTimer === null && !scope.restorePollExhausted) {
    if (restorePollRestoreId === after?.restore_id) scheduleRestorePollTick();
  }
}

/** 根据 state.restore 维护有限节流轮询：applying_* 时 250ms 一次，终态/上限即停。 */
function syncRestorePoll(next: StateDto): void {
  const restore = next.restore;
  if (!isRestoreApplying(restore)) {
    if (restorePollTimer !== null) {
      window.clearTimeout(restorePollTimer);
      restorePollTimer = null;
    }
    restorePollRestoreId = null;
    restorePollAttempts = 0;
    scope.restorePollActive = false;
    scope.restorePollAttempts = 0;
    scope.restorePollExhausted = false;
    return;
  }
  if (restorePollRestoreId !== restore.restore_id) {
    if (restorePollTimer !== null) {
      window.clearTimeout(restorePollTimer);
      restorePollTimer = null;
    }
    restorePollRestoreId = restore.restore_id;
    restorePollAttempts = 0;
    scope.restorePollExhausted = false;
  }
  scope.restorePollActive = true;
  scope.restorePollAttempts = restorePollAttempts;
  if (restorePollTimer === null) {
    if (scope.restorePollExhausted) {
      scope.restorePollActive = false;
    } else {
      scheduleRestorePollTick();
    }
  }
}

/** 手动重新读取恢复状态：重置轮询上限并立即 GET /api/state；不发送写请求。 */
export async function refreshRestoreState(): Promise<boolean> {
  if (restorePollTimer !== null) {
    window.clearTimeout(restorePollTimer);
    restorePollTimer = null;
  }
  restorePollRestoreId = null;
  restorePollAttempts = 0;
  scope.restorePollExhausted = false;
  return refreshState();
}

function disposeRestorePoll(): void {
  if (restorePollTimer !== null) {
    window.clearTimeout(restorePollTimer);
    restorePollTimer = null;
  }
  restorePollActiveState(false);
}

function restorePollActiveState(active: boolean): void {
  scope.restorePollActive = active;
  if (!active) scope.restorePollAttempts = 0;
}

function syncTrendContext(prev: StateDto | null, next: StateDto): void {
  if (!prev) {
    clearTrends();
    return;
  }
  const deviceIdentityChanged =
    prev.instance_id !== next.instance_id ||
    prev.device.known !== next.device.known ||
    (prev.device.known &&
      next.device.known &&
      (prev.device.generation !== next.device.generation || prev.device.source !== next.device.source));
  if (deviceIdentityChanged) {
    clearTrends();
    return;
  }
  if (!next.measurement.known || !prev.measurement.known) {
    clearTrends();
    return;
  }
  if (prev.measurement.revision !== next.measurement.revision) {
    pruneTrends(next.measurement);
  }
}

function applyState(raw: unknown, _origin: 'http' | 'ws'): ApplyStateResult {
  const next = normalizeState(raw);
  if (!next) return 'invalid';
  const prev = scope.state;
  if (prev && stateIsOlder(next, prev)) return 'stale';
  if (!prev || shouldClearTransient(prev, next)) clearTransientData();
  syncTrendContext(prev, next);
  syncWatchHistories(next);
  syncPlateauIdentity(next);
  syncFaultAlerts(next, prev);
  scope.state = next;
  scope.stateLoadedAt = Date.now();
  scope.stateLoadedPerf = performance.now();
  scope.stateError = null;
  syncRestorePoll(next);
  const fitted = activeFitted.value;
  if (fitted) {
    recordTrend(fitted);
    processPlateau(fitted);
  }
  ensureSelectionValid();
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
    // 草稿被已保存配置整体替换：取消本地选中与窗口解锁，避免对旧草稿的编辑状态沿用。
    selectMeasurementTag(null);
    scope.windowEditUnlocked = false;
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
    points: String(STREAM_POINTS_PER_CHANNEL * Math.max(1, channels.length)),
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
  recordTrend(fitted);
  processPlateau(fitted);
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
    for (const history of watchHistories.values()) history.interrupt();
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

let channelsChosen = false;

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
  channelsChosen = true;
  scope.preSelectionChannels = null;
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

/* ── 第二阶段：设备通讯测试 / 人工重试 ─────────────────── */

interface WriteMeta {
  requestId: string | null;
  changeId: number | null;
  errorCode: string | null;
  outcome: string | null;
  detail: string;
}

function extractWriteMeta(res: HttpResult): WriteMeta {
  const data = res.data;
  const outcome = data && typeof data.outcome === 'string' ? data.outcome : null;
  const requestId = data && typeof data.request_id === 'string' ? data.request_id : null;
  const changeId =
    data && typeof data.change_id === 'number' && Number.isFinite(data.change_id) ? data.change_id : null;
  const errorCode =
    data && typeof data.error_code === 'string'
      ? data.error_code
      : data && typeof data.code === 'string'
        ? data.code
        : null;
  return { requestId, changeId, errorCode, outcome, detail: res.message || '' };
}

function isClientRejectStatus(status: number | null): boolean {
  return status !== null && CLIENT_REJECT_STATUSES.includes(status);
}

/** 测试硬件通讯：只发送当前草稿；仅 ok:true && outcome=test_passed 视为通过。 */
export async function testDevice(): Promise<void> {
  if (scope.deviceTestFeedback.phase === 'pending') return;
  if (!scope.draftsReady) return;
  const validation = deviceValidation.value;
  if (!validation.ok || !validation.payload) {
    scope.deviceTestFeedback = {
      ...idleDeviceTestFeedback(),
      phase: 'failed',
      message: `设备草稿校验未通过，未发送通讯测试请求：${validation.errors.join(' ')}`,
    };
    return;
  }
  const payload: ApplyDevicePayload = validation.payload;
  const localRequestId = nextLocalRequestId('test');
  scope.deviceTestFeedback = {
    ...idleDeviceTestFeedback(),
    phase: 'pending',
    localRequestId,
    message: '已提交硬件通讯测试（当前草稿），等待结果…（不会应用配置或改变设备代次）',
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.postDeviceTest(payload);
  const meta = extractWriteMeta(res);
  let phase: DeviceTestFeedback['phase'];
  let message: string;
  if (res.networkError || res.timedOut) {
    phase = 'unknown';
    message = `硬件通讯测试结果未知，已重读状态。${
      res.timedOut ? '客户端等待超时，测试请求可能已在服务端执行' : '网络异常，未收到响应'
    }；未自动重试写请求。测试不回执不代表配置已生效。`;
  } else if (res.parseError || res.data === null) {
    if (isClientRejectStatus(res.httpStatus)) {
      phase = 'failed';
      message = `通讯测试请求被拒绝（HTTP ${res.httpStatus}）：${meta.detail || '服务拒绝'}${
        res.httpStatus === 403 ? '（本地会话凭据可能缺失或已失效，请刷新页面重新获取 scope_session）' : ''
      }。未应用配置。`;
    } else {
      phase = 'unknown';
      message = `硬件通讯测试结果未知，已重读状态。响应无法解析（HTTP ${res.httpStatus ?? '—'}）；未自动重试写请求。`;
    }
  } else if (res.httpStatus !== null && res.httpStatus >= 200 && res.httpStatus < 300) {
    if (res.data.ok === true && meta.outcome === 'test_passed') {
      phase = 'passed';
      message = `硬件通讯测试通过（outcome test_passed）。仅验证通讯：不是配置生效，设备代次与已生效配置不变，草稿未应用。${
        meta.detail ? `服务端说明：${meta.detail}` : ''
      }`;
    } else if (meta.outcome === 'mock') {
      phase = 'failed';
      message = `当前为模拟模式，未执行真实 ART 通讯测试（outcome mock）；不可视为测试通过。未应用配置。${
        meta.detail ? `服务端说明：${meta.detail}` : ''
      }`;
    } else if (meta.outcome && meta.outcome !== 'unknown') {
      phase = 'failed';
      message = `硬件通讯测试未通过（outcome ${meta.outcome}）：${meta.detail || '服务端未报告通过'}。未应用配置，设备代次不变。`;
    } else {
      phase = 'unknown';
      message = `硬件通讯测试结果未知，已重读状态。响应未给出明确 outcome（HTTP ${res.httpStatus ?? '—'}）；未自动重试，也不视为测试通过。`;
    }
  } else if (res.httpStatus === 504) {
    phase = 'unknown';
    message = `硬件通讯测试结果未知，已重读状态。${meta.detail || '服务端等待结果超时'}；未自动重试写请求。`;
  } else if (
    (res.httpStatus !== null && res.httpStatus >= 400 && res.httpStatus < 500 && res.httpStatus !== 408 && res.httpStatus !== 429) ||
    res.httpStatus === 503
  ) {
    phase = 'failed';
    message = `硬件通讯测试未执行/被拒绝（HTTP ${res.httpStatus}${meta.outcome ? `，outcome ${meta.outcome}` : ''}）：${
      meta.detail || '服务不可用'
    }${meta.errorCode ? `（${meta.errorCode}）` : ''}。未应用配置。`;
  } else if (meta.outcome && meta.outcome !== 'unknown') {
    phase = 'failed';
    message = `硬件通讯测试未通过（outcome ${meta.outcome}）：${meta.detail || '服务端未报告通过'}。未应用配置。`;
  } else {
    phase = 'unknown';
    message = `硬件通讯测试结果未知，已重读状态。服务端返回 HTTP ${res.httpStatus ?? '—'}，未确认测试是否执行；未自动重试。`;
  }
  await refreshState();
  scope.deviceTestFeedback = {
    phase,
    localRequestId,
    requestId: meta.requestId,
    changeId: meta.changeId,
    outcome: meta.outcome,
    message,
    errorCode: meta.errorCode,
    httpStatus: res.httpStatus,
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;
}

/**
 * 人工重试连接：POST /api/device/retry {}，由核心使用最近已生效配置（不读草稿）。
 * ok:true 只表示重试请求被接受/完成，不标记配置已应用；设备状态由权威投影决定。
 */
export async function retryDevice(): Promise<void> {
  if (scope.deviceRetryFeedback.phase === 'pending') return;
  const localRequestId = nextLocalRequestId('retry');
  scope.deviceRetryFeedback = {
    ...idleDeviceRetryFeedback(),
    phase: 'pending',
    localRequestId,
    message: '已提交通讯重试请求（使用最近生效配置，不读取草稿），等待结果…',
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.postDeviceRetry();
  const meta = extractWriteMeta(res);
  let phase: DeviceRetryFeedback['phase'];
  let message: string;
  if (res.networkError || res.timedOut) {
    phase = 'unknown';
    message = `重试连接结果未知，已重读状态。${
      res.timedOut ? '客户端等待超时，重试请求可能已在服务端执行' : '网络异常，未收到响应'
    }；未自动重试写请求。`;
  } else if (res.parseError || res.data === null) {
    if (isClientRejectStatus(res.httpStatus)) {
      phase = 'failed';
      message = `重试连接请求被拒绝（HTTP ${res.httpStatus}）：${meta.detail || '服务拒绝'}${
        res.httpStatus === 403 ? '（本地会话凭据可能缺失或已失效，请刷新页面重新获取 scope_session）' : ''
      }。未读取草稿。`;
    } else {
      phase = 'unknown';
      message = `重试连接结果未知，已重读状态。响应无法解析（HTTP ${res.httpStatus ?? '—'}）；未自动重试写请求。`;
    }
  } else if (
    res.httpStatus !== null &&
    res.httpStatus >= 200 &&
    res.httpStatus < 300 &&
    res.data.ok === true &&
    (meta.outcome === 'applied' || meta.outcome === 'restored')
  ) {
    phase = 'accepted';
    message = `重试连接请求已完成（outcome ${meta.outcome}）：${meta.detail || '核心已重新启动采集/恢复流程'}。这不表示草稿配置已应用，也不表示设备已恢复健康或输出已放行；请以权威设备状态为准。`;
  } else if (res.httpStatus !== null && res.httpStatus >= 200 && res.httpStatus < 300 && res.data.ok === true) {
    phase = 'failed';
    message = `重试连接回执异常：服务端 ok:true 但 outcome=${meta.outcome || '（空）'} 不是 applied/restored；不视为重试成功，请以权威设备状态为准。`;
  } else if (res.httpStatus === 504) {
    phase = 'unknown';
    message = `重试连接结果未知，已重读状态。${meta.detail || '服务端等待结果超时'}；未自动重试写请求。`;
  } else if (
    (res.httpStatus !== null && res.httpStatus >= 400 && res.httpStatus < 500 && res.httpStatus !== 408 && res.httpStatus !== 429) ||
    res.httpStatus === 503
  ) {
    phase = 'failed';
    message = `重试连接未执行/被拒绝（HTTP ${res.httpStatus}${meta.outcome ? `，outcome ${meta.outcome}` : ''}）：${
      meta.detail || '服务不可用'
    }${meta.errorCode ? `（${meta.errorCode}）` : ''}。`;
  } else if (meta.outcome && meta.outcome !== 'unknown') {
    phase = 'failed';
    message = `重试连接未成功（outcome ${meta.outcome}）：${meta.detail || '服务端返回未成功结果'}${
      meta.outcome === 'mock' ? '（模拟模式下不执行真实 ART 重试）' : ''
    }。请以权威设备状态为准。`;
  } else {
    phase = 'unknown';
    message = `重试连接结果未知，已重读状态。服务端返回 HTTP ${res.httpStatus ?? '—'}，未确认是否执行；未自动重试。`;
  }
  await refreshState();
  scope.deviceRetryFeedback = {
    phase,
    localRequestId,
    requestId: meta.requestId,
    changeId: meta.changeId,
    outcome: meta.outcome,
    message,
    errorCode: meta.errorCode,
    httpStatus: res.httpStatus,
  };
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

/**
 * 把当前运行任务重建为配置文档的 `feedback_workers` 段。
 *
 * 只取配置态字段（`worker_id` / `measurement_key` / `pid_config` / `target`），
 * 不写 `status` 与 `pid_revision`。反馈面板里的目标（`device_id`/IP/端口）、PID 修改
 * 以及任务增删都会因此进入另存文件，而不是沿用读取时的文件原值。
 */
function feedbackWorkersDocumentFromRuntime(workers: FeedbackEditWorkerDto[]): JsonObject[] {
  return workers.map((worker) => ({
    worker_id: worker.worker_id,
    measurement_key: worker.measurement_key,
    pid_config: worker.pid_config as unknown as JsonObject,
    target: worker.target === null ? null : (worker.target as unknown as JsonObject),
  }));
}

/** 只读读取当前运行任务（`GET /api/feedback`）；失败或形状不符返回 null，由调用方沿用文档原值。 */
async function readRuntimeFeedbackWorkers(): Promise<JsonObject[] | null> {
  try {
    const res = await api.getFeedback();
    const data = res.data;
    if (!res.ok || !data || data.ok === false) return null;
    const raw = data.workers;
    if (!Array.isArray(raw)) return null;
    const workers = raw
      .map(normalizeEditWorker)
      .filter((worker): worker is FeedbackEditWorkerDto => worker !== null);
    return feedbackWorkersDocumentFromRuntime(workers);
  } catch {
    return null;
  }
}

/** 另存为的默认文件名：带本地时间戳，避免直接覆盖现场已有的配置备份。 */
function defaultConfigFileName(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    `config-${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}` +
    `-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.json`
  );
}

/**
 * 显式“另存为…”：用浏览器“另存为”对话框（File System Access API）选择保存路径与名称，
 * 只把当前草稿文档写入用户选择的文件。
 *  - 不写服务默认用户配置（config/config.json），不应用到设备/测量/反馈；
 *  - feedback_workers 取当前运行任务（GET /api/feedback）；读取失败时沿用文档中的原列表；
 *  - 写入前经 POST /api/config/load 由服务端做文档边界校验/规范化（不写盘、不应用）；
 *  - 取消或浏览器不支持该 API 时只给回执，不写文件、不静默回退到默认配置；
 *  - 写入失败/未知不自动重试（可能已写入部分内容）。
 */
export async function saveConfig(): Promise<void> {
  if (scope.configFeedback.phase === 'pending') return;
  if (!scope.draftsReady || scope.configLoading) return;
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message: '尚未成功读取配置：另存为以已读取的配置文档为基底，请先点击“重新读取配置”。',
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
      message: `草稿校验未通过，未另存为：${errors.join(' ')}`,
      source: null,
      errorCode: null,
      httpStatus: null,
    };
    return;
  }
  const picker = typeof window !== 'undefined' ? window.showSaveFilePicker : undefined;
  if (typeof picker !== 'function') {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message:
        '当前浏览器不提供“另存为”文件对话框（需要支持 File System Access API 的 Edge/Chromium，并从本地回环地址打开页面）。未写入任何文件，服务默认用户配置未被改写。',
      source: null,
      errorCode: null,
      httpStatus: null,
    };
    return;
  }

  // “另存为”对话框必须在用户手势内发起：调用放在任何 await 之前。
  let handle: ScopeSaveFileHandle;
  try {
    handle = await picker({
      suggestedName: defaultConfigFileName(),
      types: [{ description: '配置文件', accept: { 'application/json': ['.json'] } }],
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      scope.configFeedback = {
        phase: 'canceled',
        localRequestId: null,
        message: '已取消另存为：未写入任何文件；服务默认用户配置与已生效的设备/测量/反馈均未改变。',
        source: null,
        errorCode: null,
        httpStatus: null,
      };
      return;
    }
    scope.configFeedback = {
      phase: 'failed',
      localRequestId: null,
      message: `无法打开另存为对话框（${errorMessage(error)}）：未写入任何文件。`,
      source: null,
      errorCode: null,
      httpStatus: null,
    };
    return;
  }

  const doc = buildConfigDoc(scope.rawConfig, scope.measurementDraft, dVal.payload, dVal.duration);
  // 反馈段取当前运行任务（面板改过的目标/PID 与增删都进入导出文件）；
  // 读取失败或形状不符时按约定继续另存，沿用配置文档中的原 feedback_workers。
  const runtimeWorkers = await readRuntimeFeedbackWorkers();
  if (runtimeWorkers !== null) {
    doc.feedback_workers = runtimeWorkers;
  }
  const localRequestId = nextLocalRequestId('config');
  scope.configFeedback = {
    phase: 'pending',
    localRequestId,
    message: '正在校验草稿文档并写入所选文件（仅另存，不应用到设备/测量/反馈）…',
    source: null,
    errorCode: null,
    httpStatus: null,
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.postConfigLoad({ config: doc });
  const data = res.data;
  const status = res.httpStatus;
  const errorCode =
    data && typeof data.error_code === 'string'
      ? data.error_code
      : data && typeof data.code === 'string'
        ? data.code
        : null;
  const detail = res.message || '';
  const normalized =
    res.ok && data && data.ok === true && isPlainRecord(data.config)
      ? (data.config as JsonObject)
      : null;
  if (normalized === null) {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId,
      message: `另存为前校验未通过（HTTP ${status ?? '—'}）：${detail || '服务拒绝该配置草稿'}。未写入任何文件。`,
      source: null,
      errorCode,
      httpStatus: status,
    };
    return;
  }

  // 与后端 SettingsStore 写盘格式一致（UTF-8、2 空格缩进、末尾换行）。
  const text = JSON.stringify(normalized, null, 2) + '\n';
  try {
    const writable = await handle.createWritable();
    await writable.write(text);
    await writable.close();
  } catch (error) {
    scope.configFeedback = {
      phase: 'failed',
      localRequestId,
      message:
        `写入所选文件失败（${errorMessage(error)}）：该文件可能只写了一部分或保持原样，请检查后重试；` +
        '未自动重试，也未改写服务默认用户配置。',
      source: null,
      errorCode,
      httpStatus: status,
    };
    return;
  }

  scope.configFeedback = {
    phase: 'saved',
    localRequestId,
    message:
      `已另存为「${handle.name}」（仅导出草稿，未应用到设备、测量或反馈，也未改写服务默认用户配置）。` +
      (runtimeWorkers !== null
        ? `feedback_workers 取自当前运行任务（${runtimeWorkers.length} 个）。`
        : '未读取到当前反馈任务，feedback_workers 沿用配置文档中的原列表。') +
      '要恢复到当前服务请用“从文件加载并应用”。',
    source: scope.configSource,
    errorCode: null,
    httpStatus: status,
  };
}

/* ── 测量草稿编辑动作（只改本地草稿，不发写请求） ───────── */

export function addMeasurementRow(feature: MeasurementFeature = 'Mean'): boolean {
  if (scope.measurementFeedback.phase === 'pending') return false;
  if (scope.measurementDraft.length >= MAX_MEASUREMENT_ROWS) return false;
  const preferred = scope.selectedChannels.length ? scope.selectedChannels[0] : 0;
  const row = createMeasurementRow(scope.measurementDraft, preferred, feature);
  scope.measurementDraft.push(row);
  return true;
}

export function removeMeasurementRow(key: string): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  const index = scope.measurementDraft.findIndex((row) => row.key === key);
  if (index >= 0) scope.measurementDraft.splice(index, 1);
  ensureSelectionValid();
}

/** 清空草稿列表（不会立即生效；需再点击“提交测量”发送空数组清空已生效测量）。 */
export function clearMeasurementDraft(): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  scope.measurementDraft.splice(0, scope.measurementDraft.length);
  ensureSelectionValid();
}

/** 把当前已生效测量复制为草稿（纯本地操作，不发送请求）。 */
export function loadActiveMeasurementsIntoDraft(): void {
  if (scope.measurementFeedback.phase === 'pending') return;
  const st = scope.state;
  if (!st || !st.measurement.known) return;
  selectMeasurementTag(null);
  scope.measurementDraft = measurementDraftFromConfig({
    measurements: st.measurement.specs as unknown as JsonObject[],
  });
}

/* ── 第二阶段：测量选择 / 窗口编辑 / 视野 ─────────────── */

function specForTag(tag: string): MeasurementSpecDto | null {
  const trimmed = tag.trim();
  if (!trimmed) return null;
  if (scope.selectionOrigin === 'draft') {
    const draftRow = scope.measurementDraft.find((row) => row.spec.tag.trim() === trimmed);
    if (draftRow) return canonicalSpec(draftRow.spec);
  }
  if (scope.state?.measurement.known) {
    const active = scope.state.measurement.specs.find((spec) => spec.tag === trimmed);
    if (active) return canonicalSpec(active);
  }
  return null;
}

/** 当前选中 tag 的草稿行（用于窗口拖动/数字编辑后提交）；未选或不在草稿中返回 null。 */
export function selectedDraftRow(): MeasurementDraftRow | null {
  const tag = scope.selectedMeasurementTag;
  if (!tag) return null;
  return scope.measurementDraft.find((row) => row.spec.tag.trim() === tag) ?? null;
}

/** 当前选中 tag 的生效规格（只读窗口/定位回退）。 */
export function selectedActiveSpec(): MeasurementSpecDto | null {
  const tag = scope.selectedMeasurementTag;
  if (!tag || !scope.state?.measurement.known) return null;
  return scope.state.measurement.specs.find((spec) => spec.tag === tag) ?? null;
}

export function selectedSpec(): MeasurementSpecDto | null {
  return scope.selectedMeasurementTag ? specForTag(scope.selectedMeasurementTag) : null;
}

export function selectedTagOfRow(row: MeasurementDraftRow): boolean {
  return scope.selectedMeasurementTag === row.spec.tag.trim();
}

/** 首次从总览进入诊断优先显示测量窗口最多的通道。手动选择的组合始终保留。 */
function frequentChannels(base: number[]): number[] {
  const counts = new Map<number, number>();
  for (const spec of activeSpecs.value) {
    if (!isRatioFeature(spec.feature)) counts.set(spec.channel, (counts.get(spec.channel) ?? 0) + 1);
  }
  if (!counts.size) return base;
  channelsChosen = true;
  const channels = [...counts.keys()].sort((a, b) => counts.get(b)! - counts.get(a)! || a - b);
  return [...new Set([...channels, ...base])].slice(0, MAX_VISIBLE_CHANNELS).sort((a, b) => a - b);
}

/**
 * 单击只改选中与可见通道。临时显示标量输入，Ratio 同时显示分子和分母输入。
 * 每次从原通道集合重算，至多重连一次。清除选中恢复原组合，手动勾选则接管。
 */
export function selectMeasurementTag(tag: string | null, origin: 'active' | 'draft' = 'active', arrange = false): void {
  const nextTag = tag?.trim() || null;
  if (nextTag !== scope.selectedMeasurementTag || scope.selectionOrigin !== origin) {
    scope.windowEditUnlocked = false;
  }
  scope.selectionOrigin = origin;
  const original = scope.preSelectionChannels ?? scope.selectedChannels;
  const base = arrange && !channelsChosen ? frequentChannels(original) : original;
  const spec = nextTag ? specForTag(nextTag) : null;
  const inputs = spec && isRatioFeature(spec.feature)
    ? [specForTag(spec.numerator_tag), specForTag(spec.denominator_tag)] : [spec];
  const required = new Set<number>();
  for (const input of inputs) {
    if (input && !isRatioFeature(input.feature) && Number.isInteger(input.channel) && input.channel >= 0 && input.channel < 16) {
      required.add(input.channel);
    }
  }
  const next = [...new Set([...required, ...base])].slice(0, MAX_VISIBLE_CHANNELS).sort((a, b) => a - b);
  scope.selectedMeasurementTag = nextTag;
  scope.preSelectionChannels = next.join(',') === base.join(',') ? null : base.slice();
  if (next.join(',') !== scope.selectedChannels.join(',')) {
    scope.selectedChannels = next;
    clearWaveform();
    connectStream({ resetRetry: true });
  }
}

/** 选中 tag 若已不在草稿/已生效中则清除；窗口解锁仅对“选中且在草稿中的标量行”有效。 */
export function ensureSelectionValid(): void {
  const tag = scope.selectedMeasurementTag;
  if (!tag) {
    if (scope.windowEditUnlocked) scope.windowEditUnlocked = false;
    return;
  }
  const draftRow = scope.measurementDraft.find((row) => row.spec.tag.trim() === tag);
  const active =
    scope.state?.measurement.known === true &&
    scope.state.measurement.specs.some((spec) => spec.tag === tag);
  if ((!draftRow && !active) || (scope.selectionOrigin === 'active' && !active)) {
    selectMeasurementTag(null);
    return;
  }
  if (scope.windowEditUnlocked && (!draftRow || isRatioFeature(draftRow.spec.feature))) {
    scope.windowEditUnlocked = false;
  }
}

export function canEditSelectedWindow(): boolean {
  const row = selectedDraftRow();
  if (!row || isRatioFeature(row.spec.feature)) return false;
  if (scope.selectionOrigin === 'draft') return true;
  const active = selectedActiveSpec();
  return active !== null && specsSignature([active]) === specsSignature([row.spec]);
}

/** 解锁/锁定窗口编辑：只有选中了草稿中的标量测量行时才允许解锁。 */
export function toggleWindowEdit(): boolean {
  if (scope.measurementFeedback.phase === 'pending') return false;
  if (!canEditSelectedWindow()) {
    scope.windowEditUnlocked = false;
    return false;
  }
  if (!scope.windowEditUnlocked) scope.selectionOrigin = 'draft';
  scope.windowEditUnlocked = !scope.windowEditUnlocked;
  return true;
}


/** 优先设备上实际生效的帧长。没有波形和生效参数时才借用草稿预览范围。 */
export function currentFrameDurationMs(): number | null {
  const wf = scope.waveform;
  if (wf && wf.sample_rate > 0 && wf.n_samples > 0) return wf.n_samples / wf.sample_rate * 1000;
  const active = scope.state?.device.active;
  if (active && active.sample_rate > 0 && active.record_length > 0) {
    return (active.record_length / active.sample_rate) * 1000;
  }
  if (wf && wf.time_ms.length > 0) {
    const max = Math.max(...wf.time_ms.filter(Number.isFinite));
    if (max && max > 0) return max;
  }
  const { sample_rate: rate, record_length: record } = scope.deviceDraft.config;
  if (rate !== null && record !== null && Number.isFinite(rate) && Number.isFinite(record) && rate > 0 && record > 0) {
    return (record / rate) * 1000;
  }
  return null;
}

/** 默认视野：当前波形时间范围；无波形时 [0, 帧时长]（时长未知用 1000ms 占位，仅用于绘制）。 */
export const waveformDomain = computed<{ tMin: number; tMax: number }>(() => {
  const wf = scope.waveform;
  if (wf && wf.time_ms.length > 0) {
    let tMin = Infinity;
    let tMax = -Infinity;
    for (const t of wf.time_ms) {
      if (typeof t === 'number' && Number.isFinite(t)) {
        if (t < tMin) tMin = t;
        if (t > tMax) tMax = t;
      }
    }
    if (Number.isFinite(tMin) && Number.isFinite(tMax) && tMax > tMin) return { tMin, tMax };
  }
  const duration = currentFrameDurationMs();
  return { tMin: 0, tMax: duration !== null && duration > 0 ? duration : 1000 };
});

export const waveformVisibleDomain = computed<{ tMin: number; tMax: number }>(
  () => scope.waveformView ?? waveformDomain.value,
);

export function setWaveformView(tMin: number, tMax: number): void {
  if (!Number.isFinite(tMin) || !Number.isFinite(tMax) || !(tMax > tMin)) return;
  scope.waveformView = { tMin, tMax };
}

export function resetWaveformView(): void {
  scope.waveformView = null;
}

/** 显式“定位”：选中 tag 并把视野缩放到其时间窗及两侧；仅选中不会调用此函数。 */
export function locateMeasurement(tag: string, origin: 'active' | 'draft' = 'active'): void {
  const trimmed = tag.trim();
  if (!trimmed) return;
  if (scope.selectedMeasurementTag !== trimmed || scope.selectionOrigin !== origin) selectMeasurementTag(trimmed, origin);
  const spec = specForTag(trimmed);
  if (!spec || isRatioFeature(spec.feature)) return;
  const frameDur = currentFrameDurationMs() ?? Math.max(spec.end_ms || 0, spec.start_ms + 10, 1000);
  const start = Math.max(0, spec.start_ms);
  const end = spec.end_ms === 0 ? frameDur : spec.end_ms;
  if (!(end > start)) return;
  const pad = Math.max((end - start) * 0.25, Math.min(frameDur * 0.02, 1));
  const tMin = Math.max(0, start - pad);
  const tMax = Math.min(frameDur, end + pad);
  if (!(tMax > tMin)) return;
  scope.waveformView = { tMin, tMax };
}

/**
 * 拖动窗口结束：更新选中草稿行（预览在此前只存在于画布本地），只提交一次完整有效快照。
 * 不在此处发送任何部分更新；pending 时忽略（不重复发送）。
 */
export async function commitWindowDrag(tag: string, startMs: number, endMs: number): Promise<void> {
  if (scope.measurementFeedback.phase === 'pending') return;
  const trimmed = tag.trim();
  const row = scope.measurementDraft.find((item) => item.spec.tag.trim() === trimmed);
  if (!row || isRatioFeature(row.spec.feature)) return;
  if (scope.selectedMeasurementTag !== trimmed || !scope.windowEditUnlocked) return;
  const start = Math.round(startMs * 1000) / 1000;
  const end = Math.round(endMs * 1000) / 1000;
  row.spec.start_ms = start;
  row.spec.end_ms = end;
  const validation = measurementValidation.value;
  if (!validation.ok) {
    scope.measurementFeedback = {
      ...idleCommand(),
      phase: 'failed',
      message: `窗口草稿校验未通过，未提交：${validation.errors.join(' ')}`,
    };
    return;
  }
  await submitMeasurements();
}

/**
 * 数字起止输入结束（change/blur 的 commit 事件）：仅当处于解锁且选中该行时自动提交一次；
 * 锁定时只更新草稿。校验不通过不发送请求（校验错误已实时显示）。
 */
export async function commitWindowNumericEdit(tag: string): Promise<void> {
  if (!scope.windowEditUnlocked) return;
  const trimmed = tag.trim();
  if (scope.selectedMeasurementTag !== trimmed) return;
  if (scope.measurementFeedback.phase === 'pending') return;
  const row = scope.measurementDraft.find((item) => item.spec.tag.trim() === trimmed);
  if (!row || isRatioFeature(row.spec.feature)) return;
  if (!measurementValidation.value.ok) return;
  await submitMeasurements();
}

/* ── 第二阶段：反馈编辑数据 / 完整操作 ─────────────────── */

function normalizeEditWorker(raw: unknown): FeedbackEditWorkerDto | null {
  if (!isPlainRecord(raw)) return null;
  const workerId = typeof raw.worker_id === 'string' ? raw.worker_id : '';
  if (!workerId) return null;
  return {
    worker_id: workerId,
    measurement_key: typeof raw.measurement_key === 'string' ? raw.measurement_key : '',
    status: typeof raw.status === 'string' ? raw.status : 'unknown',
    pid_revision: finiteOr(raw.pid_revision, 0),
    pid_config: normalizePidConfig(raw.pid_config),
    target: normalizeTarget(raw.target),
  };
}

let feedbackListSeq = 0;
let feedbackListPromise: Promise<boolean> | null = null;

/** GET /api/feedback：读取完整编辑数据（PID 10 项 + target + pid_revision）。只读。 */
export function refreshFeedbackList(): Promise<boolean> {
  // 所有并发调用共享一个 single-flight 刷新循环：调用即声明“需要一次新数据”。
  // 若 GET 在途时又被 state watcher/命令回执触发，循环会重读最新一次请求，所有等待者
  // 都等到最后的新数据后才 resolve，避免旧响应被丢弃后调用方拿旧 pid_revision 重建表单。
  feedbackListSeq += 1;
  if (feedbackListPromise === null) {
    feedbackListPromise = (async () => {
      let result = false;
      try {
        while (true) {
          const targetSeq = feedbackListSeq;
          scope.feedbackEdit.loading = true;
          try {
            const res = await api.getFeedback();
            if (targetSeq !== feedbackListSeq) continue;
            if (!res.ok || res.data === null) throw new Error(res.message || 'GET /api/feedback 失败');
            if (res.data.ok === false) throw new Error(res.message || '服务端拒绝读取反馈任务');
            const workersRaw = res.data.workers;
            if (!Array.isArray(workersRaw)) {
              throw new Error('响应缺少 workers 数组（不符合 GET /api/feedback 契约）');
            }
            const workers = workersRaw
              .map(normalizeEditWorker)
              .filter((worker): worker is FeedbackEditWorkerDto => worker !== null);
            scope.feedbackEdit.workers = workers;
            scope.feedbackEdit.loadedOnce = true;
            scope.feedbackEdit.loaded = true;
            scope.feedbackEdit.error = null;
            scope.feedbackEdit.fetchedAt = Date.now();
            result = true;
          } catch (error) {
            if (targetSeq !== feedbackListSeq) continue;
            scope.feedbackEdit.loaded = false;
            scope.feedbackEdit.error = `读取反馈编辑数据失败：${errorMessage(error)}`;
            result = false;
          }
          if (targetSeq === feedbackListSeq) return result;
        }
      } finally {
        feedbackListPromise = null;
        scope.feedbackEdit.loading = false;
      }
    })();
  }
  return feedbackListPromise;
}

export function feedbackEditWorker(workerId: string): FeedbackEditWorkerDto | null {
  return scope.feedbackEdit.workers.find((worker) => worker.worker_id === workerId) ?? null;
}

/** state.feedback 中 worker_id + pid_revision 签名；变化时触发 GET /api/feedback 刷新编辑数据。 */
export const feedbackRevisionSignature = computed<string>(() => {
  const fb = scope.state?.feedback;
  if (!fb || fb.known !== true) return 'unknown';
  return (fb.workers ?? [])
    .map((worker) => `${worker.worker_id}@${worker.pid_revision}`)
    .sort()
    .join('|');
});

/** 关闭终态命令回执；等待回执期间拒绝，避免把进行中的请求伪装成已结束。 */
export function dismissFeedbackCommand(): boolean {
  if (scope.feedbackCommand.phase === 'pending') return false;
  scope.feedbackCommand = idleFeedbackCommand();
  return true;
}

function pendingFeedbackCommand(action: string, workerId: string): FeedbackCommandOutcome {
  const message = '上一条反馈操作仍在等待回执；未发送新的写请求。';
  scope.feedbackCommand = {
    ...idleFeedbackCommand(),
    phase: 'failed',
    action,
    workerId,
    message,
    errorCode: 'client_pending',
  };
  return {
    phase: 'failed',
    action,
    workerId,
    message,
    errorCode: 'client_pending',
    httpStatus: null,
    requestId: null,
    changeId: null,
  };
}

const FEEDBACK_ACTION_LABEL: Record<string, string> = {
  add: '新增反馈任务',
  update_pid: '更新 PID 参数',
  update_target: '更新目标链路',
  pause: '暂停反馈任务',
  resume: '恢复反馈任务',
  remove: '移除反馈任务',
  load_batch: '整批恢复反馈任务',
};

function successMessageFor(action: string, workerId: string, detail: string): string {
  const suffix = detail ? ` 服务端说明：${detail}` : '';
  switch (action) {
    case 'add':
      return `反馈任务 ${workerId} 已创建。是否运行由核心既有许可与设备状态决定：健康 ART 上新建的真实目标任务可能按核心许可直接运行，模拟/不健康/测量失效时保持暂停；本页不额外自动放行或绕过许可，请以下方实时状态为准。${suffix}`;
    case 'update_pid':
      return `反馈任务 ${workerId} 的 PID 参数已更新（pid_revision 已由服务端递增，已重新读取）。${suffix}`;
    case 'update_target':
      return `反馈任务 ${workerId} 的目标链路已更新。按核心语义任务已暂停，需人工放行恢复；不会自动恢复输出。${suffix}`;
    case 'pause':
      return `暂停请求已完成（任务 ${workerId}）；是否已暂停以实时状态为准。${suffix}`;
    case 'resume':
      return `恢复请求已受理/完成（任务 ${workerId}）。回执不代表任务已运行或已获准输出：请以 state.feedback 实时状态与核心暂停原因为准；${suffix}`;
    case 'remove':
      return `反馈任务 ${workerId} 已移除；已重新读取状态与反馈列表。${suffix}`;
    default:
      return `${FEEDBACK_ACTION_LABEL[action] ?? action}已完成（任务 ${workerId}）。${suffix}`;
  }
}

/** 统一反馈命令回执分类：仅 HTTP 2xx 且 ok:true 为成功；业务拒绝/503 为已知失败；超时/未知只重读。 */
async function executeFeedbackCommand(
  action: string,
  workerId: string,
  request: () => Promise<HttpResult>,
): Promise<FeedbackCommandOutcome> {
  if (scope.feedbackCommand.phase === 'pending') return pendingFeedbackCommand(action, workerId);
  if (scope.restoreFeedback.phase === 'pending') {
    const message = '显式配置恢复仍在等待回执；未发送新的反馈写请求（避免与未投递恢复并发）。';
    scope.feedbackCommand = {
      ...idleFeedbackCommand(),
      phase: 'failed',
      action,
      workerId,
      message,
      errorCode: 'restore_pending',
    };
    return {
      phase: 'failed',
      action,
      workerId,
      message,
      errorCode: 'restore_pending',
      httpStatus: null,
      requestId: null,
      changeId: null,
    };
  }
  const label = `${FEEDBACK_ACTION_LABEL[action] ?? action}${workerId ? `（${workerId}）` : ''}`;
  scope.feedbackCommand = {
    ...idleFeedbackCommand(),
    phase: 'pending',
    action,
    workerId,
    message: `正在提交${label}，等待回执…`,
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await request();
  const meta = extractWriteMeta(res);
  let phase: FeedbackCommandOutcome['phase'];
  let message: string;
  const http = res.httpStatus;
  const authHint =
    http === 403
      ? '（本地会话凭据可能缺失或已失效：请刷新通过服务根路径打开的页面以重新获取 scope_session）'
      : '';
  if (res.networkError || res.timedOut) {
    phase = 'unknown';
    message = `${label}结果未知，已重读状态与反馈任务。${
      res.timedOut ? '客户端等待超时，请求可能已在服务端执行' : '网络异常，未收到响应'
    }；未自动重试写请求。`;
  } else if (res.parseError || res.data === null) {
    if (isClientRejectStatus(http)) {
      phase = 'failed';
      message = `${label}被拒绝（HTTP ${http}）：${meta.detail || '服务拒绝'}${authHint}。运行时配置保持原状。`;
    } else {
      phase = 'unknown';
      message = `${label}结果未知，已重读状态与反馈任务。响应无法解析（HTTP ${http ?? '—'}）；未自动重试写请求。`;
    }
  } else if (http !== null && http >= 200 && http < 300) {
    if (res.data.ok === true) {
      phase = 'ok';
      message = successMessageFor(action, workerId, meta.detail);
    } else if (res.data.ok === false) {
      phase = 'failed';
      message = `${label}未生效${
        meta.errorCode ? `（${meta.errorCode}）` : ''
      }：${meta.detail || '服务端业务拒绝'}。运行时配置保持原状，未自动重试。`;
    } else {
      phase = 'unknown';
      message = `${label}结果未知，已重读状态与反馈任务。响应未给出明确 ok（HTTP ${http}）；未自动重试。`;
    }
  } else if (http === 504) {
    phase = 'unknown';
    message = `${label}结果未知，已重读状态与反馈任务。${meta.detail || '服务端等待结果超时'}；未自动重试写请求。`;
  } else if (http === 503) {
    phase = 'failed';
    message = `${label}未执行（HTTP 503${meta.errorCode ? `，${meta.errorCode}` : ''}）：${
      meta.detail || '服务暂时不可用'
    }。运行时配置保持原状；未自动重试。`;
  } else if (http !== null && http >= 400 && http < 500 && http !== 408 && http !== 429) {
    phase = 'failed';
    message = `${label}被拒绝（HTTP ${http}${meta.outcome ? `，outcome ${meta.outcome}` : ''}）：${
      meta.detail || '请求被服务拒绝'
    }${authHint}。运行时配置保持原状。`;
  } else if (res.data.ok === false) {
    phase = 'failed';
    message = `${label}未生效${meta.errorCode ? `（${meta.errorCode}）` : ''}：${meta.detail || '服务端拒绝'}。`;
  } else {
    phase = 'unknown';
    message = `${label}结果未知，已重读状态与反馈任务。服务端返回 HTTP ${http ?? '—'}，未确认命令是否执行；未自动重试。`;
  }

  const outcome: FeedbackCommandOutcome = {
    phase,
    action,
    workerId,
    message,
    errorCode: meta.errorCode,
    httpStatus: http,
    requestId: meta.requestId,
    changeId: meta.changeId,
  };
  // 无论成功/失败/未知都只重读权威状态与编辑数据，不自动重发命令。
  await refreshState();
  await refreshFeedbackList();
  scope.feedbackCommand = {
    phase: outcome.phase,
    action: outcome.action,
    workerId: outcome.workerId,
    message: outcome.message,
    requestId: outcome.requestId,
    changeId: outcome.changeId,
    errorCode: outcome.errorCode,
    httpStatus: outcome.httpStatus,
    editProgress: null,
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;
  return outcome;
}

export function addFeedbackWorker(payload: {
  worker_id: string;
  measurement_key: string;
  pid_config: PidConfigDto;
  target: TargetDto | null;
}): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('add', payload.worker_id, () => api.postFeedbackWorker(payload));
}

export function pauseFeedbackWorker(workerId: string): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('pause', workerId, () => api.postFeedbackPause(workerId));
}

export function resumeFeedbackWorker(workerId: string): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('resume', workerId, () => api.postFeedbackResume(workerId));
}

export function removeFeedbackWorker(workerId: string): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('remove', workerId, () => api.deleteFeedbackWorker(workerId));
}

export function updateFeedbackPid(
  workerId: string,
  pidConfig: PidConfigDto,
  expectedPidRevision: number,
): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('update_pid', workerId, () =>
    api.putFeedbackPid(workerId, { pid_config: pidConfig, expected_pid_revision: expectedPidRevision }),
  );
}

export function updateFeedbackTarget(
  workerId: string,
  target: TargetDto | null,
  expectedPidRevision: number,
): Promise<FeedbackCommandOutcome> {
  return executeFeedbackCommand('update_target', workerId, () =>
    api.putFeedbackTarget(workerId, { target, expected_pid_revision: expectedPidRevision }),
  );
}

export interface FeedbackEditSubmitResult {
  phase: 'ok' | 'failed' | 'unknown';
  message: string;
  pidUpdated: boolean;
  targetUpdated: boolean;
}

/**
 * 编辑已有反馈任务：先 PID（expected=打开表单时的 revision），成功并刷新 revision 后再 target
 * （expected=本次 PID 更新后的精确 revision；若刷新版本包含其他修改或同名重建则目标不提交并要求重开）；
 * PID 失败/刷新失败不提交 target。仅改 target 时直接用 baseRevision。
 * 成功后不自动恢复任务：target 变更由核心暂停，需人工确认恢复。
 */
export async function applyFeedbackEdit(input: {
  workerId: string;
  baseRevision: number;
  pidChanged: boolean;
  pidConfig: PidConfigDto;
  targetChanged: boolean;
  target: TargetDto | null;
}): Promise<FeedbackEditSubmitResult> {
  const { workerId } = input;
  if (!Number.isInteger(input.baseRevision) || input.baseRevision < 0) {
    return { phase: 'failed', message: '缺少有效的 pid_revision；请关闭后重新打开编辑表单。', pidUpdated: false, targetUpdated: false };
  }
  if (!input.pidChanged && !input.targetChanged) {
    return { phase: 'failed', message: '未检测到 PID 或目标链路修改，未发送写请求。', pidUpdated: false, targetUpdated: false };
  }
  if (scope.feedbackCommand.phase === 'pending') {
    pendingFeedbackCommand(input.pidChanged ? 'update_pid' : 'update_target', workerId);
    return { phase: 'failed', message: '上一条反馈操作仍在等待回执；未发送新的写请求。', pidUpdated: false, targetUpdated: false };
  }

  let pidUpdated = false;
  let targetUpdated = false;
  let revision = input.baseRevision;
  let pidStage: FeedbackEditStageStatus = 'not_requested';
  let targetStage: FeedbackEditStageStatus = input.targetChanged ? 'not_submitted' : 'not_requested';

  const setEditProgress = () => {
    scope.feedbackCommand = {
      ...scope.feedbackCommand,
      editProgress: { pid: pidStage, target: targetStage },
    };
  };

  if (input.pidChanged) {
    const pidOutcome = await updateFeedbackPid(workerId, input.pidConfig, input.baseRevision);
    if (pidOutcome.phase !== 'ok') {
      pidStage = pidOutcome.phase === 'unknown' ? 'unknown' : 'rejected';
      targetStage = input.targetChanged ? 'not_submitted' : 'not_requested';
      let message = scope.feedbackCommand.message;
      if (input.targetChanged) {
        const suffix = pidOutcome.phase === 'unknown'
          ? '目标链路修改未提交（未发送目标请求；PID 更新结果未确认）。'
          : '目标链路修改未提交（PID 更新未成功）。';
        message = `${pidOutcome.message} ${suffix}`;
      }
      scope.feedbackCommand = {
        ...scope.feedbackCommand,
        message,
        editProgress: { pid: pidStage, target: targetStage },
      };
      return { phase: pidOutcome.phase, message, pidUpdated: false, targetUpdated: false };
    }
    pidUpdated = true;
    pidStage = 'confirmed';
    setEditProgress();
    if (input.targetChanged) {
      const refreshed = feedbackEditWorker(workerId);
      if (!scope.feedbackEdit.loaded || !refreshed || !Number.isFinite(refreshed.pid_revision)) {
        targetStage = 'not_submitted';
        const message = `PID 参数已更新，但重新读取反馈编辑数据失败（或未找到 ${workerId}），目标链路修改未提交；请手动刷新后仅重试目标修改。`;
        scope.feedbackCommand = {
          ...scope.feedbackCommand,
          phase: 'failed',
          message,
          errorCode: 'feedback_refresh_failed',
          editProgress: { pid: pidStage, target: targetStage },
        };
        return { phase: 'failed', message, pidUpdated: true, targetUpdated: false };
      }
      // 本次 PID 更新在核心精确推进 +1；若刷新版本不是该预期值，说明期间有
      // 其他 PID/target 修改或同名重建，不能把额外推进的版本当作本次编辑结果。
      const expectedRevision = input.baseRevision + 1;
      if (refreshed.pid_revision !== expectedRevision) {
        targetStage = 'not_submitted';
        const message = `PID 已提交，但刷新读到任务 ${workerId} 的 pid_revision=${refreshed.pid_revision}（本次 PID 更新预期为 ${expectedRevision}），期间可能有其他修改或同名重建；目标未提交，请重开编辑表单核对后再修改。`;
        scope.feedbackCommand = {
          ...scope.feedbackCommand,
          phase: 'failed',
          message,
          errorCode: 'feedback_pid_revision_conflict',
          editProgress: { pid: pidStage, target: targetStage },
        };
        return { phase: 'failed', message, pidUpdated: true, targetUpdated: false };
      }
      revision = refreshed.pid_revision;
    }
  }

  if (input.targetChanged) {
    const targetOutcome = await updateFeedbackTarget(workerId, input.target, revision);
    if (targetOutcome.phase !== 'ok') {
      targetStage = targetOutcome.phase === 'unknown' ? 'unknown' : 'rejected';
      let message = scope.feedbackCommand.message;
      if (pidUpdated) {
        const status = [
          targetOutcome.httpStatus !== null ? `HTTP ${targetOutcome.httpStatus}` : '',
          targetOutcome.errorCode ?? '',
        ].filter(Boolean).join('，') || '无明确状态码';
        message = targetOutcome.phase === 'unknown'
          ? `PID 参数已更新（已提交）；目标链路结果未知（未确认是否生效，${status}）；未自动重试，请重新读取最新编辑数据核对。`
          : `PID 参数已更新（已提交）；目标链路更新被拒绝（${status}）；未自动重试，请重新读取最新编辑数据核对。`;
      }
      scope.feedbackCommand = {
        ...scope.feedbackCommand,
        message,
        editProgress: { pid: pidStage, target: targetStage },
      };
      return { phase: targetOutcome.phase, message, pidUpdated, targetUpdated: false };
    }
    targetStage = 'confirmed';
    targetUpdated = true;
    if (pidUpdated) {
      scope.feedbackCommand = {
        ...scope.feedbackCommand,
        message: `PID 参数与目标链路均已更新（任务 ${workerId}）。目标变更后任务由核心暂停，需人工放行恢复；不会自动恢复输出。`,
        editProgress: { pid: pidStage, target: targetStage },
      };
    } else {
      setEditProgress();
    }
  }
  const phase = scope.feedbackCommand.phase === 'ok' ? 'ok' : scope.feedbackCommand.phase === 'unknown' ? 'unknown' : 'failed';
  setEditProgress();
  return { phase, message: scope.feedbackCommand.message, pidUpdated, targetUpdated };
}

/* ── 第二阶段：显式应用当前草稿的测量与反馈（不应用 device / 不写文件） ── */

/**
 * POST /api/config/restore {config: 当前完整草稿文档, restore_feedback: true}。
 * 只有 ok:true 且 outcome=applied 才显示恢复完成；measurement applied 但 feedback_failed
 * 分开显示“测量已生效、反馈未恢复”；cancelled/失败/超时明确提示；未知不自动重试。
 */
export async function restoreDraftMeasurementsAndFeedback(): Promise<void> {
  if (scope.restoreFeedback.phase === 'pending') return;
  if (!scope.draftsReady) return;
  if (
    scope.feedbackCommand.phase === 'pending' ||
    scope.configFeedback.phase === 'pending' ||
    scope.measurementFeedback.phase === 'pending'
  ) {
    scope.restoreFeedback = {
      ...idleConfigRestoreFeedback(),
      phase: 'failed',
      message: '已有写操作仍在等待回执（反馈命令 / 配置保存 / 测量提交）；为避免并发冲突，未发送恢复请求。',
    };
    return;
  }
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    scope.restoreFeedback = {
      ...idleConfigRestoreFeedback(),
      phase: 'failed',
      message: '尚未成功读取配置，无法构造当前完整配置文档；未发送恢复请求。请先“重新读取配置”。',
    };
    return;
  }
  const mVal = measurementValidation.value;
  if (!mVal.ok) {
    scope.restoreFeedback = {
      ...idleConfigRestoreFeedback(),
      phase: 'failed',
      message: `测量草稿校验未通过，未发送恢复请求：${mVal.errors.join(' ')}`,
    };
    return;
  }
  const dVal = deviceValidation.value;
  if (!dVal.ok || !dVal.payload || dVal.duration === null) {
    scope.restoreFeedback = {
      ...idleConfigRestoreFeedback(),
      phase: 'failed',
      message: `设备草稿校验未通过，无法构造完整配置文档（恢复不会应用 device）：${dVal.errors.join(' ')}`,
    };
    return;
  }

  const doc = buildConfigDoc(scope.rawConfig, scope.measurementDraft, dVal.payload, dVal.duration);
  const localRequestId = nextLocalRequestId('restore');
  scope.restoreFeedback = {
    ...idleConfigRestoreFeedback(),
    phase: 'pending',
    localRequestId,
    message: '已提交“应用当前草稿的测量与反馈”，等待回执…（不应用 device 配置，不写入保存文件）',
  };
  scope.hasSessionCookie = api.readSessionToken() !== null;

  const res = await api.postConfigRestore({ config: doc, restore_feedback: true });
  const data = res.data;
  const http = res.httpStatus;
  const meta = extractWriteMeta(res);
  const outcomeRaw = data && typeof data.outcome === 'string' ? data.outcome.trim() : '';
  const outcome = outcomeRaw || (res.networkError || res.timedOut ? 'unknown' : '');
  const restoreIdRaw = data && typeof data.restore_id === 'number' && Number.isFinite(data.restore_id) ? data.restore_id : null;
  let revision: number | null =
    data && typeof data.measurement_revision === 'number' && Number.isFinite(data.measurement_revision)
      ? data.measurement_revision
      : null;
  if (revision === null && data && isPlainRecord(data.measurement)) {
    const status = data.measurement.status;
    if (isPlainRecord(status) && typeof status.revision === 'number' && Number.isFinite(status.revision)) {
      revision = status.revision;
    }
  }
  const feedbackDetail =
    data && isPlainRecord(data.feedback) && typeof data.feedback.message === 'string'
      ? data.feedback.message.trim()
      : '';
  const detail = meta.detail || '';
  const revText = revision !== null ? `（revision v${revision}）` : '';
  const authHint =
    http === 403
      ? '（本地会话凭据可能缺失或已失效：请刷新通过服务根路径打开的页面以重新获取 scope_session）'
      : '';

  let phase: ConfigRestoreFeedback['phase'];
  let message: string;
  let measurementApplied: boolean | null = null;
  let feedbackOk: boolean | null = null;
  let errorCode = meta.errorCode;

  if (res.networkError || res.timedOut) {
    phase = 'unknown';
    message = `恢复结果未知，已重读状态与反馈任务。${
      res.timedOut ? '客户端等待超时，恢复请求可能已在服务端执行' : '网络异常，未收到响应'
    }；未自动重试写请求。请检查 state.restore 与已生效测量/反馈。`;
  } else if (res.parseError || data === null) {
    if (isClientRejectStatus(http)) {
      phase = 'failed';
      message = `恢复请求被拒绝（HTTP ${http}）：${detail || '服务拒绝'}${authHint}。未应用 device 配置。`;
    } else {
      phase = 'unknown';
      message = `恢复结果未知，已重读状态与反馈任务。响应无法解析（HTTP ${http ?? '—'}）；未自动重试写请求。`;
    }
  } else if (http !== null && http >= 200 && http < 300) {
    if (outcome === 'applied' && data.ok === true) {
      phase = 'applied';
      measurementApplied = true;
      feedbackOk = data.feedback !== null && data.feedback !== undefined
        ? isPlainRecord(data.feedback) && data.feedback.ok === true
        : null;
      const feedbackText =
        data.feedback === null || data.feedback === undefined
          ? '未投递反馈批次（配置未包含 feedback_workers 或未请求反馈恢复；既有反馈任务保留）'
          : '已按当前配置投递反馈批次（以列表与 state.feedback 为准）';
      message = `恢复完成（outcome applied）：测量草稿已生效${revText}；${feedbackText}。未应用 device 配置，也未自动放行真实输出；带真实目标的恢复任务保持暂停，需人工放行。${
        detail ? ` 服务端说明：${detail}` : ''
      }`;
    } else if (outcome === 'feedback_failed') {
      phase = 'partial';
      measurementApplied = true;
      feedbackOk = false;
      if (revision === null) revision = null;
      message = `测量草稿已生效${revText}，但反馈任务未恢复（outcome feedback_failed）：${
        feedbackDetail || detail || '反馈批次未生效'
      }。既有反馈任务按核心语义保留；未应用 device 配置。`;
    } else if (outcome === 'cancelled') {
      phase = 'cancelled';
      measurementApplied = false;
      feedbackOk = null;
      message = `恢复已取消（outcome cancelled）：${
        detail || '可能被新的恢复或手动反馈操作取代'
      }；未投递旧反馈批次。未应用 device 配置。`;
    } else if (outcome.startsWith('measurement_')) {
      phase = 'failed';
      measurementApplied = false;
      feedbackOk = null;
      message = `测量草稿未生效（outcome ${outcome}）：${detail || '测量提交未成功'}。未投递反馈批次，既有反馈任务保留；未应用 device 配置。`;
    } else if (outcome === 'unknown' || outcome === '') {
      if (outcome === '' && data.ok === false) {
        phase = 'failed';
        message = `恢复未生效：${detail || '服务端返回失败但未给出 outcome'}。未应用 device 配置。`;
      } else {
        phase = 'unknown';
        message = `恢复结果未知，已重读状态与反馈任务。服务端未给出明确 applied outcome；未自动重试。请检查 state.restore、已生效测量与反馈。`;
      }
    } else if (data.ok === true) {
      // 非约定 outcome 但 ok:true：不冒充 applied，按未知处理。
      phase = 'unknown';
      message = `恢复结果未知，已重读状态与反馈任务。服务端返回 ok:true 但 outcome=${outcome} 不是 applied；未自动重试，也不显示恢复完成。`;
    } else {
      phase = 'failed';
      message = `恢复未生效（outcome ${outcome}）：${detail || feedbackDetail || '服务端返回未应用结果'}。未应用 device 配置。`;
    }
  } else if (http === 504) {
    phase = 'unknown';
    message = `恢复结果未知，已重读状态与反馈任务。${detail || '服务端等待结果超时'}；未自动重试写请求。请检查 state.restore 与已生效测量/反馈。`;
  } else if (http === 503) {
    phase = 'failed';
    message = `恢复未执行（HTTP 503${errorCode ? `，${errorCode}` : ''}）：${detail || '服务暂时不可用'}。未应用 device 配置；未自动重试。`;
  } else if (http !== null && http >= 400 && http < 500 && http !== 408 && http !== 429) {
    phase = 'failed';
    message = `恢复请求被拒绝（HTTP ${http}）：${detail || '服务拒绝'}${authHint}。未应用 device 配置。`;
  } else if (outcome && outcome !== 'unknown') {
    phase = 'failed';
    message = `恢复未生效（outcome ${outcome}）：${detail || '服务端返回未应用结果'}。未应用 device 配置。`;
  } else {
    phase = 'unknown';
    message = `恢复结果未知，已重读状态与反馈任务。服务端返回 HTTP ${http ?? '—'}，未确认恢复是否执行；未自动重试。`;
  }

  // 只读刷新 state 与反馈编辑数据（不重读配置，避免覆盖草稿；不写保存文件）。
  await refreshState();
  await refreshFeedbackList();
  if (revision === null && scope.state?.restore?.known === true) {
    const sr = scope.state.restore;
    if (sr.phase === 'applied' || sr.outcome === 'applied' || sr.outcome === 'feedback_failed') {
      revision = sr.measurement_revision;
    }
  }
  if (restoreIdRaw !== null) {
    scope.restoreFeedback = {
      phase,
      localRequestId,
      restoreId: restoreIdRaw,
      outcome: outcome || (phase === 'unknown' ? 'unknown' : ''),
      message,
      measurementRevision: revision,
      measurementApplied,
      feedbackOk,
      errorCode,
      httpStatus: http,
    };
  } else {
    scope.restoreFeedback = {
      phase,
      localRequestId,
      restoreId: scope.state?.restore?.known ? scope.state.restore.restore_id : null,
      outcome: outcome || (phase === 'unknown' ? 'unknown' : ''),
      message,
      measurementRevision: revision,
      measurementApplied,
      feedbackOk,
      errorCode,
      httpStatus: http,
    };
  }
  scope.hasSessionCookie = api.readSessionToken() !== null;
}

/* ── 从本机文件加载配置并自动应用（设备 → 测量与反馈） ── */

/** 与后端 MAX_BODY_BYTES 一致的请求体上限（约 1MB）；超限在浏览器侧直接拒绝。 */
const MAX_CONFIG_FILE_BYTES = 1024 * 1024;

export function configImportBlockedReason(): string {
  if (!scope.draftsReady) return '草稿正在读取初始化…';
  if (
    ['reading', 'validating', 'applying_device', 'applying_restore'].includes(scope.configImport.phase)
  ) {
    return '上一次文件加载/应用仍在进行…';
  }
  if (scope.configLoading) return '正在读取配置…';
  if (scope.configFeedback.phase === 'pending') return '上一次保存仍在等待回执…';
  if (scope.deviceFeedback.phase === 'pending') return '设备命令仍在等待回执…';
  if (scope.measurementFeedback.phase === 'pending') return '测量提交仍在等待回执…';
  if (scope.feedbackCommand.phase === 'pending') return '反馈命令仍在等待回执…';
  if (scope.restoreFeedback.phase === 'pending') return '恢复仍在等待回执…';
  return '';
}

/**
 * 从本机 JSON 文件加载完整配置并自动应用。
 *
 * 顺序：读文件 → 后端校验（POST /api/config/load，不写盘不应用）→ 替换全部草稿 →
 * 自动 apply 设备（POST /api/device/apply）→ 设备 applied 后才 restore 测量与反馈
 * （POST /api/config/restore）。任一步失败/未知即停止后续步骤，不自动重试；不写入
 * 用户配置文件；真实反馈目标沿用 restore 语义保持暂停，需人工放行。
 */
export async function importConfigFile(file: File): Promise<void> {
  const busy = configImportBlockedReason();
  if (busy) {
    scope.configImport = { phase: 'failed', fileName: file.name, message: `未读取文件：${busy}` };
    return;
  }
  if (file.size > MAX_CONFIG_FILE_BYTES) {
    scope.configImport = {
      phase: 'failed',
      fileName: file.name,
      message: `文件过大（${file.size} 字节，上限 ${MAX_CONFIG_FILE_BYTES} 字节）；未发送校验请求。`,
    };
    return;
  }
  scope.configImport = { phase: 'reading', fileName: file.name, message: '正在读取文件…' };
  let text: string;
  try {
    text = await file.text();
  } catch (error) {
    scope.configImport = {
      phase: 'failed', fileName: file.name, message: `读取文件失败：${errorMessage(error)}`,
    };
    return;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    scope.configImport = {
      phase: 'failed', fileName: file.name, message: `文件不是有效 JSON：${errorMessage(error)}`,
    };
    return;
  }
  if (!isPlainRecord(parsed)) {
    scope.configImport = {
      phase: 'failed', fileName: file.name, message: '文件顶层必须是 JSON 对象（配置文档）；未应用任何配置。',
    };
    return;
  }

  scope.configImport = { phase: 'validating', fileName: file.name, message: '正在校验配置文档…' };
  scope.hasSessionCookie = api.readSessionToken() !== null;
  const res = await api.postConfigLoad({ config: parsed as Record<string, unknown> });
  const data = res.data;
  if (!res.ok || !data || data.ok !== true || !isPlainRecord(data.config)) {
    const detail =
      (data && typeof data.message === 'string' && data.message) || res.message || '服务端拒绝该配置文档';
    scope.configImport = {
      phase: 'failed',
      fileName: file.name,
      message: `配置文档校验未通过，未替换草稿也未应用：${detail}`,
    };
    return;
  }

  // 校验通过：整体替换草稿（与“重新读取配置”同一回填路径，只是来源是文件）。
  const loadedDoc = cloneJson(data.config as JsonObject);
  scope.rawConfig = loadedDoc;
  scope.configSource = typeof data.source === 'string' ? data.source : 'file';
  if (typeof data.feedback_source === 'string') scope.feedbackSource = data.feedback_source;
  scope.configLoadedAt = Date.now();
  scope.configLoadedOnce = true;
  scope.configError = null;
  const loadedDevice = deviceDraftFromConfig(scope.rawConfig);
  scope.deviceDraft = loadedDevice.draft;
  scope.deviceLoadNotes = loadedDevice.notes;
  scope.measurementDraft = measurementDraftFromConfig(scope.rawConfig);
  // 草稿被文件整体替换：取消旧草稿的测量选中与窗口解锁状态。
  selectMeasurementTag(null);
  scope.windowEditUnlocked = false;

  // 缺 device/measurements 段时草稿会退化为内置默认设备或空测量列表；此时不自动应用，
  // 避免用默认设备参数连接真实 ART，或用空快照清空当前生效测量。
  const missingSections = ['device', 'measurements'].filter((key) => !(key in loadedDoc));
  if (missingSections.length > 0) {
    scope.configImport = {
      phase: 'failed',
      fileName: file.name,
      message: `文件缺少 ${missingSections.join('、')} 段：草稿已按文件替换，但未自动应用设备/测量/反馈。请核对草稿后在设备与配置文件面板手动应用。`,
    };
    return;
  }

  scope.configImport = {
    phase: 'applying_device',
    fileName: file.name,
    message: '已加载并校验文件；正在应用设备配置（连接 ART 并开始采集）…',
  };
  await applyDevice();
  if (scope.deviceFeedback.phase !== 'applied') {
    const phase: ConfigImportPhase = scope.deviceFeedback.phase === 'unknown' ? 'unknown' : 'failed';
    scope.configImport = {
      phase,
      fileName: file.name,
      message: `设备配置未应用成功（${scope.deviceFeedback.message}）。已停止：未提交测量与反馈，未自动重试；草稿已替换为文件内容。`,
    };
    return;
  }

  scope.configImport = {
    phase: 'applying_restore',
    fileName: file.name,
    message: '设备已应用；正在提交测量草稿并恢复反馈任务…',
  };
  await restoreDraftMeasurementsAndFeedback();
  const restorePhase = scope.restoreFeedback.phase;
  if (restorePhase === 'applied') {
    scope.configImport = {
      phase: 'applied',
      fileName: file.name,
      message:
        '文件配置已应用：设备、测量与反馈均有成功回执。真实反馈目标保持暂停，需在反馈任务管理中人工放行；用户配置文件未被改写。',
    };
  } else if (restorePhase === 'partial') {
    scope.configImport = {
      phase: 'partial',
      fileName: file.name,
      message: '设备已应用、测量已生效，但反馈任务未恢复（以反馈列表为准）。未自动重试；用户配置文件未被改写。',
    };
  } else if (restorePhase === 'unknown') {
    scope.configImport = {
      phase: 'unknown',
      fileName: file.name,
      message: '设备已应用；测量/反馈结果未知，已重读状态。未自动重试，请核对 state.restore 与反馈列表。',
    };
  } else {
    scope.configImport = {
      phase: 'failed',
      fileName: file.name,
      message: `设备已应用，但测量/反馈未生效（${scope.restoreFeedback.message}）。未自动重试；用户配置文件未被改写。`,
    };
  }
}

/* ── 初始化 / 清理 ────────────────────────────────────── */

export function disposeStream(): void {
  if (clockTimer !== null) {
    window.clearInterval(clockTimer);
    clockTimer = null;
  }
  socketSeq += 1;
  clearReconnectTimer();
  disposeRestorePoll();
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
let feedbackWatchInstalled = false;

/**
 * 启动顺序：先并行 GET /api/state 与 GET /api/config（只读），再建立 WS。
 * 另外只读 GET /api/feedback 获取完整编辑数据；不发送任何写请求。
 * 启动恢复由后端负责：前端只展示 state.restore，并在 applying_* 时短暂有限轮询 state。
 */
export function init(): Promise<void> {
  if (initPromise) return initPromise;
  initPromise = (async () => {
    scope.bootStarted = true;
    scope.draftsReady = false;
    if (!feedbackWatchInstalled) {
      feedbackWatchInstalled = true;
      // state.feedback 的 worker 集合 / pid_revision 变化时刷新完整编辑数据（不依赖新帧）。
      watch(
        feedbackRevisionSignature,
        (next, prev) => {
          if (next !== 'unknown' && next !== prev) void refreshFeedbackList();
        },
        { flush: 'post' },
      );
    }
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
    void refreshFeedbackList();
    connectStream({ resetRetry: true });
  })();
  return initPromise;
}
