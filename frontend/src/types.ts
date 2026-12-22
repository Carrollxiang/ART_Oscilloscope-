/**
 * 与 scope/web.py 固定的第一阶段 HTTP / WebSocket DTO 契约。
 * 这里只描述浏览器真正消费的字段；未知字段由草稿层原样保留。
 */

export type JsonObject = Record<string, unknown>;

/* ── 设备 ─────────────────────────────────────────────── */

/** art_params：必须恰好 7 个字段。 */
export interface ArtParams {
  device_name: string;
  ai_channels: string;
  terminal_config: string;
  read_timeout: number;
  trigger_source: string;
  trigger_slope: string;
  trigger_level: number;
}

/** device_config：必须恰好 10 个 DeviceConfig 字段。 */
export interface DeviceConfigDto {
  sample_rate: number;
  channels_enabled: number[];
  vertical_ranges: number[];
  channel_min_vals: number[];
  channel_max_vals: number[];
  trigger_source: number;
  trigger_level: number;
  trigger_slope: string;
  record_length: number;
  acquisition_mode: string;
}

export interface ApplyDevicePayload {
  art_params: ArtParams;
  device_config: DeviceConfigDto;
}

/** GET /api/state 中 device 的只读投影（已生效摘要，不是草稿）。 */
export interface ActiveConfigDto {
  device_name: string;
  ai_channels: string;
  sample_rate: number;
  record_length: number;
  acquisition_mode: string;
  terminal_config: string;
  read_timeout: number;
  trigger_source: string;
  trigger_slope: string;
  trigger_level: number;
}

export interface DeviceStatusDto {
  known: boolean;
  generation: number;
  source: string;
  state: string;
  message: string;
  config_revision: number;
  active: ActiveConfigDto | null;
  silence_timeout_s: number;
  incident_id: string;
  recovery_attempt: number;
  requires_attention: boolean;
  output_allowed: boolean | null;
}

/* ── 测量 ─────────────────────────────────────────────── */

/** MeasurementSpec 的 11 个 dataclass 字段；运行时提交必须恰好只含这些。 */
export interface MeasurementSpecDto {
  tag: string;
  channel: number;
  start_ms: number;
  end_ms: number;
  feature: string;
  semantic: string;
  numerator_tag: string;
  denominator_tag: string;
  plateau_check: boolean;
  plateau_abs_v: number;
  plateau_rel: number;
}

export interface MeasurementStateDto {
  known: boolean;
  revision: number;
  specs: MeasurementSpecDto[];
  tag_versions: Record<string, number>;
}

export interface SubmitMeasurementsPayload {
  specs: MeasurementSpecDto[];
}

export interface PlateauQualityDto {
  mean?: number;
  vpp?: number;
  limit?: number;
  sample_count?: number;
  start_ms?: number;
  end_ms?: number;
  exceeded?: boolean;
}

/** 当前读数的联合投影：GET /api/state.latest_fitted 与 WS measurement 同形。 */
export interface FittedSnapshotDto {
  sequence_num: number;
  source: string;
  device_generation: number;
  measurement_revision: number;
  acquired_at: number;
  age_s: number;
  pipeline_latency_ms: number;
  measurements: Record<string, number>;
  invalid_reasons: Record<string, string>;
  plateau_quality: Record<string, PlateauQualityDto>;
}

/* ── 反馈（第一阶段只读展示，不提供编辑/放行） ───────────── */

export interface FeedbackStateDto {
  known: boolean;
  running_count?: number;
  total_count?: number;
  workers?: unknown[];
}

/* ── 状态 ─────────────────────────────────────────────── */

export interface StateDto {
  ok?: boolean;
  instance_id: string;
  mock: boolean | null;
  running: boolean | null;
  device: DeviceStatusDto;
  measurement: MeasurementStateDto;
  latest_fitted: FittedSnapshotDto | null;
  feedback: FeedbackStateDto;
}

export interface WaveformChannelDto {
  channel: number;
  values: Array<number | null>;
}

export interface WaveformData {
  source: string;
  device_generation: number;
  sequence_num: number;
  sample_rate: number;
  n_samples: number;
  points: number;
  age_s: number;
  time_ms: number[];
  channels: WaveformChannelDto[];
}

export type WsMessage =
  | { type: 'state'; data: StateDto }
  | { type: 'waveform'; data: WaveformData }
  | { type: 'measurement'; data: FittedSnapshotDto }
  | { type: 'error'; data: { code?: string; message?: string } };

/* ── 配置 ─────────────────────────────────────────────── */

export interface ConfigResponse {
  ok?: boolean;
  source: string;
  feedback_source?: string;
  config: JsonObject;
}

export interface PutConfigPayload {
  config: JsonObject;
}

/* ── 写请求响应（已知业务拒绝也走 HTTP 200） ─────────────── */

export interface DeviceApplyResponse {
  ok?: boolean;
  request_id?: string;
  change_id?: number;
  action?: string;
  outcome?: string;
  message?: string;
  error_code?: string;
  status?: unknown;
  [key: string]: unknown;
}

export interface MeasurementSubmitResponse {
  ok?: boolean;
  request_id?: string;
  change_id?: number;
  action?: string;
  outcome?: string;
  message?: string;
  error_code?: string;
  status?: { revision?: number; tag_versions?: Record<string, number> } | null;
  [key: string]: unknown;
}

/** 传输层结果：不抛异常，便于区分“业务拒绝”和“结果未知”。 */
export interface HttpResult {
  /** HTTP 2xx、JSON 解析成功且响应是对象。 */
  ok: boolean;
  httpStatus: number | null;
  data: JsonObject | null;
  networkError: boolean;
  timedOut: boolean;
  parseError: boolean;
  message: string;
}
