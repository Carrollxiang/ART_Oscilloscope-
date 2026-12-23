/**
 * 草稿模型与纯函数：配置文档 ⇄ 设备/测量草稿、校验、运行时快照与写回。
 *
 * 关键边界：
 *  - 设备 apply 只发送完整 7 个 art_params + 10 个 DeviceConfig 字段（不带未知字段）。
 *  - 测量 submit 只发送 MeasurementSpec 的 11 个字段（剥离 name / channel_name / 未知字段）。
 *  - 配置保存才写回 {params, config, duration} 旧格式，并保留 channels、未编辑/未知字段、
 *    feedback_workers（显式 [] 保留；缺失时不凭空创建）。
 */

import type {
  ApplyDevicePayload,
  ArtParams,
  DeviceConfigDto,
  JsonObject,
  MeasurementSpecDto,
} from './types';
import { channelLabel } from './format';

export const TERMINAL_CONFIGS = ['NRSE', 'RSE', 'DIFFERENTIAL', 'PSEUDODIFFERENTIAL', 'DEFAULT'] as const;
export const TRIGGER_SLOPES = ['rising', 'falling'] as const;
export const ACQUISITION_MODES = ['continuous', 'finite'] as const;
export const CHANNEL_MIN_INDEX = 0;
export const CHANNEL_MAX_INDEX = 15;
export const CHANNEL_LIMIT = 16;
export const MAX_MEASUREMENT_ROWS = 64;
export const DEFAULT_VERTICAL_RANGE = 5.0;
export const DEFAULT_CHANNEL_MIN = -10.0;
export const DEFAULT_CHANNEL_MAX = 10.0;

/** 第二阶段支持的全部测量特征（写入 MeasurementSpec.feature）。 */
export const MEASUREMENT_FEATURES = ['Mean', 'Vpp', 'Vmax', 'Vmin', 'Ratio'] as const;
export type MeasurementFeature = (typeof MEASUREMENT_FEATURES)[number];
/** 标量特征（单通道时间窗），Ratio 之外的四种。 */
export const SCALAR_FEATURES = ['Mean', 'Vpp', 'Vmax', 'Vmin'] as const;

/* ── 草稿类型 ─────────────────────────────────────────── */

export interface ArtParamsDraft {
  device_name: string;
  ai_channels: string;
  terminal_config: string;
  read_timeout: number | null;
  trigger_source: string;
  trigger_slope: string;
  trigger_level: number | null;
}

export interface DeviceConfigDraft {
  sample_rate: number | null;
  channels_enabled: number[];
  vertical_ranges: number[];
  channel_min_vals: number[];
  channel_max_vals: number[];
  trigger_source: number | null;
  trigger_level: number | null;
  trigger_slope: string;
  record_length: number | null;
  acquisition_mode: string;
}

export interface DeviceDraft {
  params: ArtParamsDraft;
  config: DeviceConfigDraft;
  duration: number | null;
}

export interface MeasurementDraftRow {
  /** 仅用于本地 v-for 与错误定位的稳定键，不写入配置或运行时载荷。 */
  key: string;
  spec: MeasurementSpecDto;
  /** 仅用于配置草稿显示的名称；运行时提交时剥离。 */
  name: string;
  /** 已加载行中不属于 MeasurementSpec / name / channel_name 的未知字段，写回时原样保留。 */
  extra: JsonObject;
  /** 历史兼容字段：第二阶段全部特征均可编辑，恒为 false。 */
  locked: boolean;
}

export interface DeviceValidation {
  ok: boolean;
  errors: string[];
  payload: ApplyDevicePayload | null;
  duration: number | null;
}

export interface MeasurementValidation {
  ok: boolean;
  rowErrors: Record<string, string[]>;
  errors: string[];
  warnings: string[];
  specs: MeasurementSpecDto[];
}

/* ── 通用 JSON 与数值工具 ─────────────────────────────── */

export function asRecord(value: unknown): JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as JsonObject)
    : {};
}

export function isPlainRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

export function round6(value: number): number {
  return Math.round(value * 1e6) / 1e6;
}

function finiteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

/** 读取有限数；缺失或非数时回退默认值，保留 0/负数交由校验暴露问题。 */
function numberOr(raw: unknown, fallback: number): number {
  return finiteNumber(raw) ? raw : fallback;
}

function stringOr(raw: unknown, fallback: string): string {
  return typeof raw === 'string' ? raw : fallback;
}

function intOr(raw: unknown, fallback: number): number {
  return finiteNumber(raw) && Number.isInteger(raw) ? raw : fallback;
}

function last<T>(list: readonly T[]): T | undefined {
  return list.length ? list[list.length - 1] : undefined;
}

/* ── AI 通道解析（与 scope.hardware.device_settings.parse_ai_channels 一致） ── */

/** 支持 aiN 或 aiN:aiM 的连续通道；非法草稿返回 []。 */
export function parseAiChannels(text: unknown): number[] {
  if (typeof text !== 'string') return [];
  const match = /^ai([0-9]{1,2})(?::([0-9]{1,2}))?$/.exec(text.trim().toLowerCase());
  if (!match) return [];
  const start = Number(match[1]);
  const end = Number(match[2] ?? match[1]);
  if (!(start <= end && end < CHANNEL_LIMIT)) return [];
  const out: number[] = [];
  for (let ch = start; ch <= end; ch += 1) out.push(ch);
  return out;
}

export function channelsAreContiguous(channels: number[]): boolean {
  return channels.length > 0 && channels.every((ch, index) => ch === channels[0] + index);
}

function padArrayWith(arr: number[], minLength: number, fallback: number): void {
  while (arr.length < minLength) arr.push(fallback);
}

function readNumberArray(raw: unknown, fallback: number, minLength: number): number[] {
  const src = Array.isArray(raw) ? raw : [];
  const out: number[] = [];
  for (const entry of src) out.push(finiteNumber(entry) ? entry : fallback);
  padArrayWith(out, minLength, fallback);
  return out;
}

/** 在 AI 通道变化后按需把量程数组补到最新通道索引。保留已有（含多余的）条目。 */
export function ensureDeviceRangeArrays(draft: DeviceDraft): void {
  const channels = parseAiChannels(draft.params.ai_channels);
  const lastChannel = last(channels);
  const needed = lastChannel === undefined ? CHANNEL_LIMIT : lastChannel + 1;
  padArrayWith(draft.config.vertical_ranges, needed, DEFAULT_VERTICAL_RANGE);
  padArrayWith(draft.config.channel_min_vals, needed, DEFAULT_CHANNEL_MIN);
  padArrayWith(draft.config.channel_max_vals, needed, DEFAULT_CHANNEL_MAX);
}

/* ── 默认设备草稿 ─────────────────────────────────────── */

export function makeDefaultDeviceDraft(): DeviceDraft {
  return {
    params: {
      device_name: 'Dev42',
      ai_channels: 'ai0:15',
      terminal_config: 'NRSE',
      read_timeout: 5,
      trigger_source: 'ai12',
      trigger_slope: 'rising',
      trigger_level: 1,
    },
    config: {
      sample_rate: 30000,
      channels_enabled: Array.from({ length: CHANNEL_LIMIT }, (_, index) => index),
      vertical_ranges: Array.from({ length: CHANNEL_LIMIT }, () => DEFAULT_VERTICAL_RANGE),
      channel_min_vals: Array.from({ length: CHANNEL_LIMIT }, () => DEFAULT_CHANNEL_MIN),
      channel_max_vals: Array.from({ length: CHANNEL_LIMIT }, () => DEFAULT_CHANNEL_MAX),
      trigger_source: 0,
      trigger_level: 0,
      trigger_slope: 'rising',
      record_length: 15000,
      acquisition_mode: 'continuous',
    },
    duration: 0.5,
  };
}

/**
 * 从已保存配置的 device 段构造草稿。
 * 兼容旧格式 {params, config, duration}；数组按启用通道补齐默认量程，已有条目保留。
 */
export function deviceDraftFromConfig(config: JsonObject | null): { draft: DeviceDraft; notes: string[] } {
  const notes: string[] = [];
  const base = makeDefaultDeviceDraft();
  const rawDevice = asRecord(asRecord(config).device);
  if (Object.keys(rawDevice).length === 0) {
    notes.push('配置中没有 device 段，已使用内置初始设备草稿（未保存、未应用）。');
    return { draft: base, notes };
  }
  const rawParams = asRecord(rawDevice.params);
  const rawConfig = asRecord(rawDevice.config);

  const aiText = typeof rawParams.ai_channels === 'string' ? rawParams.ai_channels : base.params.ai_channels;
  const channels = parseAiChannels(aiText);
  const lastChannel = last(channels);
  const needed = lastChannel === undefined ? CHANNEL_LIMIT : lastChannel + 1;

  const sampleRate = numberOr(rawConfig.sample_rate, 30000);
  let recordLength: number | null = null;
  if (finiteNumber(rawConfig.record_length)) recordLength = Math.round(rawConfig.record_length);
  let duration: number;
  if (recordLength !== null && sampleRate > 0) {
    duration = round6(recordLength / sampleRate);
  } else if (finiteNumber(rawDevice.duration) && rawDevice.duration > 0) {
    duration = round6(rawDevice.duration);
  } else {
    duration = 0.5;
  }
  if (recordLength === null) recordLength = Math.round(duration * sampleRate);
  if (duration <= 0 || duration > 60) notes.push('已保存配置的时长超出常用范围，草稿保留原值，请先修正再应用。');

  const fallbackTrigger = channels.includes(12) ? 'ai12' : channels.length ? `ai${channels[0]}` : 'ai12';
  const params: ArtParamsDraft = {
    device_name: stringOr(rawParams.device_name, base.params.device_name),
    ai_channels: aiText,
    terminal_config: stringOr(rawParams.terminal_config, base.params.terminal_config),
    read_timeout: numberOr(rawParams.read_timeout, base.params.read_timeout ?? 5),
    trigger_source:
      typeof rawParams.trigger_source === 'string' ? rawParams.trigger_source : fallbackTrigger,
    trigger_slope: stringOr(rawParams.trigger_slope, base.params.trigger_slope),
    trigger_level: numberOr(rawParams.trigger_level, base.params.trigger_level ?? 1),
  };

  const cfg: DeviceConfigDraft = {
    sample_rate: sampleRate,
    // channels_enabled 始终由 ai_channels 推导，保证与 AI 通道连续列表一致。
    channels_enabled: channels,
    vertical_ranges: readNumberArray(rawConfig.vertical_ranges, DEFAULT_VERTICAL_RANGE, needed),
    channel_min_vals: readNumberArray(rawConfig.channel_min_vals, DEFAULT_CHANNEL_MIN, needed),
    channel_max_vals: readNumberArray(rawConfig.channel_max_vals, DEFAULT_CHANNEL_MAX, needed),
    trigger_source: intOr(rawConfig.trigger_source, 0),
    trigger_level: numberOr(rawConfig.trigger_level, 0),
    trigger_slope: stringOr(rawConfig.trigger_slope, 'rising'),
    record_length: recordLength,
    acquisition_mode: stringOr(rawConfig.acquisition_mode, 'continuous'),
  };

  if (!Array.isArray(rawConfig.vertical_ranges) || !Array.isArray(rawConfig.channel_min_vals) || !Array.isArray(rawConfig.channel_max_vals)) {
    notes.push('已保存配置缺少部分量程数组，缺失条目已按默认量程（±10 V / 5 V）补齐。');
  }

  return { draft: { params, config: cfg, duration }, notes };
}

/**
 * 修改 ai_channels 文本时同步 channels_enabled、量程数组，并在连续模式下把
 * 落在新范围之外的 aiN 触发源调整为首个新通道（界面会显示调整提示）。
 */
export function applyAiChannelsText(
  draft: DeviceDraft,
  newText: string,
): { channels: number[]; triggerAdjusted: boolean; previousTrigger: string } {
  const previousTrigger = draft.params.trigger_source;
  draft.params.ai_channels = newText;
  const channels = parseAiChannels(newText);
  draft.config.channels_enabled = channels.slice();
  ensureDeviceRangeArrays(draft);
  let triggerAdjusted = false;
  const trigger = previousTrigger.trim();
  if (
    channels.length > 0 &&
    draft.config.acquisition_mode === 'continuous' &&
    /^ai\d+$/i.test(trigger) &&
    !channels.some((ch) => `ai${ch}` === trigger.toLowerCase())
  ) {
    draft.params.trigger_source = `ai${channels[0]}`;
    triggerAdjusted = true;
  }
  return { channels, triggerAdjusted, previousTrigger };
}

/* ── 设备草稿校验与运行时载荷 ─────────────────────────── */

/**
 * 构造 apply 载荷所需的数组副本：保留已有条目与多余长度，仅为缺失的通道索引补默认量程。
 * 不静默修复已存在但非法的值（如 NaN / min >= max），由 validateDeviceDraft 报错。
 */
function buildDeviceArrays(draft: DeviceDraft, channels: number[]) {
  const lastChannel = last(channels);
  const needed = lastChannel === undefined ? 0 : lastChannel + 1;
  const vertical = draft.config.vertical_ranges.slice();
  const mins = draft.config.channel_min_vals.slice();
  const maxs = draft.config.channel_max_vals.slice();
  padArrayWith(vertical, needed, DEFAULT_VERTICAL_RANGE);
  padArrayWith(mins, needed, DEFAULT_CHANNEL_MIN);
  padArrayWith(maxs, needed, DEFAULT_CHANNEL_MAX);
  return { vertical, mins, maxs };
}

export function validateDeviceDraft(draft: DeviceDraft): DeviceValidation {
  const errors: string[] = [];
  const params = draft.params;
  const config = draft.config;

  const deviceName = params.device_name.trim();
  if (!deviceName) errors.push('设备名不能为空。');

  const aiText = params.ai_channels.trim().toLowerCase();
  const channels = parseAiChannels(aiText);
  if (channels.length === 0) {
    errors.push('AI 通道无效：须为 ai0 或 ai0:15 形式的连续通道，范围 0–15。');
  } else if (
    config.channels_enabled.length !== channels.length ||
    !config.channels_enabled.every((ch, index) => ch === channels[index])
  ) {
    errors.push('channels_enabled 与 AI 通道不一致（内部草稿同步异常，请重新读取配置）。');
  }

  const terminal = params.terminal_config.trim();
  if (!(TERMINAL_CONFIGS as readonly string[]).includes(terminal)) {
    errors.push('接地方式（terminal_config）须为 NRSE / RSE / DIFFERENTIAL / PSEUDODIFFERENTIAL / DEFAULT。');
  }

  if (params.read_timeout === null || !finiteNumber(params.read_timeout) || params.read_timeout <= 0 || params.read_timeout > 60) {
    errors.push('读取超时（read_timeout）须为 (0, 60] 秒内的有限数。');
  }

  const artSlope = params.trigger_slope.trim();
  if (!(TRIGGER_SLOPES as readonly string[]).includes(artSlope)) {
    errors.push('ART 触发斜率须为 rising 或 falling。');
  }
  if (params.trigger_level === null || !finiteNumber(params.trigger_level)) {
    errors.push('ART 触发电平须为有限数。');
  }
  const artTrigger = params.trigger_source.trim();
  if (artTrigger && channels.length > 0 && config.acquisition_mode === 'continuous') {
    const lower = artTrigger.toLowerCase();
    if (!channels.some((ch) => `ai${ch}` === lower)) {
      errors.push(`连续模式下 ART 触发源（${artTrigger}）必须属于当前启用通道；可改为 ai${channels[0]} 或留空关闭触发。`);
    }
  }

  const mode = config.acquisition_mode;
  if (!(ACQUISITION_MODES as readonly string[]).includes(mode)) {
    errors.push('采集模式须为 continuous（连续）或 finite（有限）。');
  }

  const rate = config.sample_rate;
  if (rate === null || !finiteNumber(rate) || rate <= 0 || rate > 250000) {
    errors.push('采样率（sample_rate）须为 (0, 250000] Sa/s 内的有限数。');
  }

  const duration = draft.duration;
  if (duration === null || !finiteNumber(duration) || duration <= 0 || duration > 60) {
    errors.push('时长（duration）须为 (0, 60] 秒内的有限数。');
  }

  const recordLength = config.record_length;
  const maxRecord = rate !== null && finiteNumber(rate) && rate > 0 ? Math.floor(rate * 60) : null;
  if (
    recordLength === null ||
    !finiteNumber(recordLength) ||
    !Number.isInteger(recordLength) ||
    recordLength < 2 ||
    (maxRecord !== null && recordLength > maxRecord)
  ) {
    errors.push(
      maxRecord !== null
        ? `记录长度（record_length）须为 2–${maxRecord} 之间的整数（帧时长不超过 60 秒）。`
        : '记录长度（record_length）须为不小于 2 的整数。',
    );
  }

  if (config.trigger_source === null || !finiteNumber(config.trigger_source) || !Number.isInteger(config.trigger_source) || config.trigger_source < 0 || config.trigger_source > 15) {
    errors.push('硬件触发通道（config.trigger_source）须为 0–15 的整数。');
  }
  const cfgSlope = config.trigger_slope.trim();
  if (!(TRIGGER_SLOPES as readonly string[]).includes(cfgSlope)) {
    errors.push('硬件触发斜率须为 rising 或 falling。');
  }
  if (config.trigger_level === null || !finiteNumber(config.trigger_level)) {
    errors.push('硬件触发电平须为有限数。');
  }

  const arrays = buildDeviceArrays(draft, channels);
  if (channels.length > 0) {
    for (const ch of channels) {
      const vertical = arrays.vertical[ch];
      const lo = arrays.mins[ch];
      const hi = arrays.maxs[ch];
      if (!finiteNumber(vertical)) {
        errors.push(`${channelLabel(ch)} 垂直量程（vertical_ranges[${ch}]）须为有限数。`);
      }
      if (!finiteNumber(lo) || !finiteNumber(hi)) {
        errors.push(`${channelLabel(ch)} 电压量程缺失或不是有限数（min / max）。`);
      } else if (!(lo < hi)) {
        errors.push(`${channelLabel(ch)} 电压量程无效：下限必须小于上限（当前 ${lo} / ${hi} V）。`);
      }
    }
  }

  const rateOk = rate !== null && finiteNumber(rate) && rate > 0 && rate <= 250000;
  const durationOk = duration !== null && finiteNumber(duration) && duration > 0 && duration <= 60;
  const recordOk =
    recordLength !== null &&
    finiteNumber(recordLength) &&
    Number.isInteger(recordLength) &&
    recordLength >= 2 &&
    (maxRecord === null || recordLength <= maxRecord);

  // 只有全部字段可用时才生成载荷；任何错误都不应产生半成品请求。
  const ok = errors.length === 0;
  let payload: ApplyDevicePayload | null = null;
  if (ok && rateOk && durationOk && recordOk && rate !== null && duration !== null && recordLength !== null) {
    const artParams: ArtParams = {
      device_name: deviceName,
      ai_channels: aiText,
      terminal_config: terminal,
      read_timeout: params.read_timeout as number,
      trigger_source: artTrigger,
      trigger_slope: artSlope,
      trigger_level: params.trigger_level as number,
    };
    const deviceConfig: DeviceConfigDto = {
      sample_rate: rate,
      channels_enabled: channels.slice(),
      vertical_ranges: arrays.vertical,
      channel_min_vals: arrays.mins,
      channel_max_vals: arrays.maxs,
      trigger_source: config.trigger_source as number,
      trigger_level: config.trigger_level as number,
      trigger_slope: cfgSlope,
      record_length: recordLength,
      acquisition_mode: mode,
    };
    payload = { art_params: artParams, device_config: deviceConfig };
  }

  return { ok, errors, payload, duration: durationOk ? duration : null };
}

/** 当前草稿的运行时载荷签名；无效草稿返回 null，用于“与上次成功应用一致”提示。 */
export function devicePayloadSignature(validation: DeviceValidation): string | null {
  if (!validation.payload) return null;
  return JSON.stringify(validation.payload);
}

/* ── 测量草稿 ─────────────────────────────────────────── */

let rowKeySeq = 0;
function nextRowKey(): string {
  rowKeySeq += 1;
  return `mrow-${rowKeySeq}`;
}

export function isMeanFeature(feature: string): boolean {
  return feature.trim().toLowerCase() === 'mean';
}

export function isRatioFeature(feature: string): boolean {
  return feature.trim().toLowerCase() === 'ratio';
}

export function isScalarFeature(feature: string): boolean {
  const key = feature.trim().toLowerCase();
  return key === 'mean' || key === 'vpp' || key === 'vmax' || key === 'vmin';
}

export function isKnownFeature(feature: string): boolean {
  return isScalarFeature(feature) || isRatioFeature(feature);
}

/**
 * 规范化 Ratio 中“不使用”的字段：channel=0、start_ms=0、end_ms=0。
 * 核心的 Ratio 规格忽略这些字段；统一为 0 使草稿回读、运行时提交与版本比较一致。
 */
export function canonicalSpec(spec: Partial<MeasurementSpecDto> | null | undefined): MeasurementSpecDto {
  const normalized = normalizeSpec(spec);
  if (isRatioFeature(normalized.feature)) {
    return { ...normalized, channel: 0, start_ms: 0, end_ms: 0 };
  }
  return normalized;
}

export function createMeasurementSpec(partial: Partial<MeasurementSpecDto> = {}): MeasurementSpecDto {
  return {
    tag: partial.tag ?? '',
    channel: partial.channel ?? 0,
    start_ms: partial.start_ms ?? 0,
    end_ms: partial.end_ms ?? 0,
    feature: partial.feature ?? 'Mean',
    semantic: partial.semantic ?? '',
    numerator_tag: partial.numerator_tag ?? '',
    denominator_tag: partial.denominator_tag ?? '',
    plateau_check: partial.plateau_check ?? false,
    plateau_abs_v: partial.plateau_abs_v ?? 0.01,
    plateau_rel: partial.plateau_rel ?? 0.05,
  };
}

/** 仅取 MeasurementSpec 的 11 个字段并做稳定化；用于运行时提交与版本比较。 */
export function normalizeSpec(spec: Partial<MeasurementSpecDto> | null | undefined): MeasurementSpecDto {
  const raw = spec ?? {};
  return {
    tag: typeof raw.tag === 'string' ? raw.tag.trim() : '',
    channel: finiteNumber(raw.channel) ? raw.channel : 0,
    start_ms: finiteNumber(raw.start_ms) ? raw.start_ms : 0,
    end_ms: finiteNumber(raw.end_ms) ? raw.end_ms : 0,
    feature: typeof raw.feature === 'string' ? raw.feature.trim() : 'Mean',
    semantic: typeof raw.semantic === 'string' ? raw.semantic : '',
    numerator_tag: typeof raw.numerator_tag === 'string' ? raw.numerator_tag.trim() : '',
    denominator_tag: typeof raw.denominator_tag === 'string' ? raw.denominator_tag.trim() : '',
    plateau_check: raw.plateau_check === true,
    plateau_abs_v: finiteNumber(raw.plateau_abs_v) ? raw.plateau_abs_v : 0.01,
    plateau_rel: finiteNumber(raw.plateau_rel) ? raw.plateau_rel : 0.05,
  };
}

/** 草稿行 → 运行时 MeasurementSpec（只含 11 个字段）。 */
export function rowToSpec(row: MeasurementDraftRow): MeasurementSpecDto {
  return canonicalSpec(row.spec);
}

export function rowsToSpecs(rows: MeasurementDraftRow[]): MeasurementSpecDto[] {
  return rows.map(rowToSpec);
}

const SPEC_KEYS = [
  'tag',
  'channel',
  'start_ms',
  'end_ms',
  'feature',
  'semantic',
  'numerator_tag',
  'denominator_tag',
  'plateau_check',
  'plateau_abs_v',
  'plateau_rel',
] as const;

const ROW_DISPLAY_KEYS = new Set<string>(['name', 'channel_name']);

/** 从保存的 measurements 段构造草稿行；保留 name / channel_name 之外的未知字段到 extra。 */
export function measurementDraftFromConfig(config: JsonObject | null): MeasurementDraftRow[] {
  const rawRows = asRecord(config).measurements;
  if (!Array.isArray(rawRows)) return [];
  const rows: MeasurementDraftRow[] = [];
  for (const item of rawRows) {
    const raw = asRecord(item);
    const spec = createMeasurementSpec({
      tag: stringOr(raw.tag, ''),
      channel: numberOr(raw.channel, 0),
      start_ms: numberOr(raw.start_ms, 0),
      end_ms: numberOr(raw.end_ms, 0),
      feature: stringOr(raw.feature, 'Mean') || 'Mean',
      semantic: stringOr(raw.semantic, ''),
      numerator_tag: stringOr(raw.numerator_tag, ''),
      denominator_tag: stringOr(raw.denominator_tag, ''),
      plateau_check: typeof raw.plateau_check === 'boolean' ? raw.plateau_check : false,
      plateau_abs_v: numberOr(raw.plateau_abs_v, 0.01),
      plateau_rel: numberOr(raw.plateau_rel, 0.05),
    });
    const extra: JsonObject = {};
    for (const key of Object.keys(raw)) {
      if ((SPEC_KEYS as readonly string[]).includes(key) || ROW_DISPLAY_KEYS.has(key)) continue;
      extra[key] = cloneJson(raw[key]);
    }
    rows.push({
      key: nextRowKey(),
      spec,
      name: typeof raw.name === 'string' ? raw.name : '',
      extra,
      locked: false,
    });
  }
  return rows;
}

const FEATURE_TAG_PREFIX: Record<string, string> = {
  mean: 'mean',
  vpp: 'vpp',
  vmax: 'vmax',
  vmin: 'vmin',
  ratio: 'ratio',
};

/**
 * 生成一个新的测量草稿行：唯一稳定 tag、默认整帧窗口（end_ms=0 表示帧尾）。
 * feature 默认 Mean（保持第一阶段“新增 Mean”语义）；Ratio 不使用 channel/时间窗。
 */
export function createMeasurementRow(
  existing: MeasurementDraftRow[],
  preferredChannel = 0,
  feature: MeasurementFeature = 'Mean',
): MeasurementDraftRow {
  const tags = new Set(existing.map((row) => row.spec.tag.trim()));
  const prefix = FEATURE_TAG_PREFIX[feature.trim().toLowerCase()] ?? 'mean';
  let n = 1;
  while (tags.has(`${prefix}${n}`)) n += 1;
  const ratio = isRatioFeature(feature);
  const channel =
    !ratio && Number.isInteger(preferredChannel) && preferredChannel >= 0 && preferredChannel < CHANNEL_LIMIT
      ? preferredChannel
      : 0;
  return {
    key: nextRowKey(),
    spec: createMeasurementSpec({
      tag: `${prefix}${n}`,
      channel: ratio ? 0 : channel,
      start_ms: 0,
      end_ms: 0,
      feature,
      numerator_tag: '',
      denominator_tag: '',
    }),
    name: '',
    extra: {},
    locked: false,
  };
}

/** 提交/保存时把一行草稿写回配置格式：保留显示字段与未知字段。 */
export function rowToConfigRow(row: MeasurementDraftRow): JsonObject {
  const spec = rowToSpec(row);
  return {
    ...cloneJson(row.extra),
    tag: spec.tag,
    name: row.name,
    channel: spec.channel,
    channel_name: channelLabel(spec.channel),
    feature: spec.feature,
    start_ms: spec.start_ms,
    end_ms: spec.end_ms,
    semantic: spec.semantic,
    numerator_tag: spec.numerator_tag,
    denominator_tag: spec.denominator_tag,
    plateau_check: spec.plateau_check,
    plateau_abs_v: spec.plateau_abs_v,
    plateau_rel: spec.plateau_rel,
  };
}

/** 草稿规格快照的规范化字符串，用于与 state.measurement.specs 比较。 */
export function specsSignature(specs: MeasurementSpecDto[]): string {
  return JSON.stringify(specs.map((spec) => canonicalSpec(spec)));
}

/**
 * 校验全部测量草稿行。规则与 MeasurementSpec.__post_init__ 对齐，
 * 只阻止会让权威路径必然拒绝或产生歧义的输入；业务窗口/通道有效性仍由核心裁决。
 */
export function validateMeasurementDraft(
  rows: MeasurementDraftRow[],
  deviceDraft?: DeviceDraft | null,
): MeasurementValidation {
  const rowErrors: Record<string, string[]> = {};
  const errors: string[] = [];
  const warnings: string[] = [];
  const specs: MeasurementSpecDto[] = [];

  const addRowError = (row: MeasurementDraftRow, index: number, message: string) => {
    const key = row.key;
    if (!rowErrors[key]) rowErrors[key] = [];
    if (!rowErrors[key].includes(message)) rowErrors[key].push(message);
    const tag = row.spec.tag.trim();
    const prefix = `第 ${index + 1} 行${tag ? `（${tag}）` : ''}`;
    errors.push(`${prefix}：${message}`);
  };

  const tagCounts = new Map<string, number>();
  for (const row of rows) {
    const tag = row.spec.tag.trim();
    if (tag) tagCounts.set(tag, (tagCounts.get(tag) ?? 0) + 1);
  }

  const deviceChannels = parseAiChannels(deviceDraft?.params.ai_channels);
  let frameDurationMs: number | null = null;
  if (deviceDraft) {
    const rate = deviceDraft.config.sample_rate;
    const record = deviceDraft.config.record_length;
    if (rate !== null && finiteNumber(rate) && rate > 0 && record !== null && finiteNumber(record)) {
      frameDurationMs = (record / rate) * 1000;
    }
  }

  // Ratio 的分子/分母只能引用本快照内可用的标量测量 tag（排除 Ratio 自身与其他 Ratio）。
  const scalarTagCounts = new Map<string, number>();
  for (const row of rows) {
    if (isRatioFeature(row.spec.feature)) continue;
    const t = row.spec.tag.trim();
    if (t) scalarTagCounts.set(t, (scalarTagCounts.get(t) ?? 0) + 1);
  }

  rows.forEach((row, index) => {
    const spec = row.spec;
    const tag = spec.tag.trim();
    const ratio = isRatioFeature(spec.feature);
    if (!tag) {
      addRowError(row, index, 'tag 不能为空（稳定 tag 用于标识与反馈订阅）。');
    } else if ((tagCounts.get(tag) ?? 0) > 1) {
      addRowError(row, index, `tag 重复：“${tag}” 必须唯一。`);
    }

    if (typeof spec.feature !== 'string' || !spec.feature.trim()) {
      addRowError(row, index, 'feature 不能为空。');
    } else if (!isKnownFeature(spec.feature)) {
      addRowError(row, index, `feature “${spec.feature}” 未识别；须为 Vpp / Vmax / Vmin / Mean / Ratio。`);
    }

    if (ratio) {
      // Ratio 不使用通道/时间窗；只校验分子/分母引用。
      const num = spec.numerator_tag.trim();
      const den = spec.denominator_tag.trim();
      if (!num) addRowError(row, index, 'Ratio 行缺少分子 numerator_tag。');
      if (!den) addRowError(row, index, 'Ratio 行缺少分母 denominator_tag。');
      if (num && den && num === den) {
        addRowError(row, index, 'Ratio 行的分子与分母不能相同。');
      }
      if (tag && (num === tag || den === tag)) {
        addRowError(row, index, 'Ratio 行不能引用自身 tag。');
      }
      if (num && num !== tag && !scalarTagCounts.has(num)) {
        addRowError(row, index, `分子 numerator_tag “${num}” 必须是本快照内可用的标量测量 tag（Vpp/Vmax/Vmin/Mean）。`);
      }
      if (den && den !== tag && !scalarTagCounts.has(den)) {
        addRowError(row, index, `分母 denominator_tag “${den}” 必须是本快照内可用的标量测量 tag（Vpp/Vmax/Vmin/Mean）。`);
      }
    } else {
      if (typeof spec.channel !== 'number' || !Number.isInteger(spec.channel) || spec.channel < 0 || spec.channel >= CHANNEL_LIMIT) {
        addRowError(row, index, '通道须为 0–15 的整数。');
      }
      if (typeof spec.start_ms !== 'number' || !Number.isFinite(spec.start_ms) || spec.start_ms < 0) {
        addRowError(row, index, '起始时间（start_ms）须为非负有限数。');
      }
      if (typeof spec.end_ms !== 'number' || !Number.isFinite(spec.end_ms) || spec.end_ms < 0) {
        addRowError(row, index, '结束时间（end_ms）须为非负有限数（0 表示帧尾）。');
      } else if (spec.end_ms > 0 && Number.isFinite(spec.start_ms) && spec.end_ms <= spec.start_ms) {
        addRowError(row, index, '结束时间（end_ms）必须大于起始时间（start_ms）；0 表示到帧尾。');
      }
    }

    if (typeof spec.plateau_check !== 'boolean') {
      addRowError(row, index, 'plateau_check 须为布尔值。');
    }
    for (const [key, value] of [
      ['plateau_abs_v', spec.plateau_abs_v],
      ['plateau_rel', spec.plateau_rel],
    ] as const) {
      if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
        addRowError(row, index, `${key} 须为非负有限数。`);
      }
    }

    // 软提示：不会阻止提交，由核心按实际设备/测量状态给出无效原因。
    if (!ratio && deviceDraft && Number.isInteger(spec.channel) && deviceChannels.length > 0 && !deviceChannels.includes(spec.channel)) {
      warnings.push(
        `第 ${index + 1} 行（${tag || '未命名'}）使用 ${channelLabel(spec.channel)}，不在当前设备草稿启用通道内；提交后可能无有效读数。`,
      );
    }
    if (!ratio && frameDurationMs !== null) {
      const start = spec.start_ms;
      const end = spec.end_ms === 0 ? frameDurationMs : spec.end_ms;
      if (Number.isFinite(start) && Number.isFinite(end) && (start >= frameDurationMs || end > frameDurationMs + 1e-9)) {
        warnings.push(
          `第 ${index + 1} 行（${tag || '未命名'}）时间窗超出当前设备草稿帧时长（${Math.round(frameDurationMs)} ms）；提交后可能无有效读数。`,
        );
      }
    }

    specs.push(rowToSpec(row));
  });

  return { ok: errors.length === 0, rowErrors, errors, warnings, specs };
}

/* ── 配置文档写回 ─────────────────────────────────────── */

/**
 * 构造 PUT /api/config 的完整文档：
 *  - 以本次读取到的原始文档为基底，保留 channels、未知顶层字段、未编辑字段；
 *  - feedback_workers 原样保留：显式 [] 仍为 []，缺失则保持缺失（不凭空造任务）；
 *  - device 写回旧格式 {params, config, duration}（保留 params/config 内未知字段）；
 *  - measurements 写回草稿行，保留显示字段 name/channel_name 与未知字段。
 */
export function buildConfigDoc(
  rawConfig: JsonObject,
  rows: MeasurementDraftRow[],
  devicePayload: ApplyDevicePayload,
  duration: number,
): JsonObject {
  const doc = cloneJson(rawConfig);
  const rawDevice = asRecord(doc.device);
  doc.device = {
    ...rawDevice,
    params: { ...asRecord(rawDevice.params), ...devicePayload.art_params },
    config: { ...asRecord(rawDevice.config), ...devicePayload.device_config },
    duration,
  };
  doc.measurements = rows.map(rowToConfigRow);
  return doc;
}
