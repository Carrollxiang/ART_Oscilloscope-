/**
 * 独立回放页的只读 DTO。
 * 字段按 doc/project/MEASUREMENT_HISTORY_IMPLEMENTATION.md 的只读接口契约；
 * `session_id` 同时出现在 definitions 与 points 中（应用重启后 tag version 可能从 1 重新开始，
 * 因此定义/曲线段身份必须使用 session_id + tag_version，而不是只用 version）。
 */

export interface HistoryMonth {
  month: string;
  first_utc: string;
  last_utc: string;
  size_bytes: number;
}

export interface HistoryMeta {
  ok: boolean;
  schema_version: number;
  directory: string;
  timezone: string;
  server_time_utc: string;
  latest_committed_utc: string | null;
  months: HistoryMonth[];
}

export interface HistoryItem {
  tag: string;
  name: string;
  unit: string;
  feature: string;
  first_utc: string;
  last_utc: string;
  point_count: number;
  versions: number[];
}

export interface ItemsResponse {
  ok: boolean;
  from: string;
  to: string;
  items: HistoryItem[];
}

export interface HistoryDefinition {
  session_id: string;
  tag: string;
  version: number;
  revision: number;
  name: string;
  unit: string;
  feature: string;
  channel: number;
  start_ms: number;
  end_ms: number;
  semantic: string;
  numerator_tag: string;
  denominator_tag: string;
  plateau_check: boolean;
  plateau_abs_v: number;
  plateau_rel: number;
  valid_from_utc: string;
  valid_to_utc: string | null;
  observed_at_utc: string;
}

export interface HistoryPoint {
  start_utc: string;
  end_utc: string;
  mean: number | null;
  std: number | null;
  min: number | null;
  min_at_utc: string | null;
  max: number | null;
  max_at_utc: string | null;
  valid_count: number;
  invalid_count: number;
  gap_flags: number;
  quality: Record<string, unknown>;
  session_id: string;
  tag_version: number;
  revision: number;
  segment_id: string;
  merged_count: number;
}

export interface HistoryGap {
  kind: string;
  start_utc: string;
  end_utc: string | null;
  observed_at_utc: string;
  details: Record<string, unknown>;
  tag?: string | null;
}

export interface SeriesItem {
  tag: string;
  name: string;
  unit: string;
  feature: string;
  definitions: HistoryDefinition[];
  points: HistoryPoint[];
  gaps: HistoryGap[];
}

export interface FeedbackInterval {
  worker_id: string;
  measurement_key: string;
  status: string;
  preset_value: number | null;
  stop_reason: string;
  chain_type: string;
  target_info: string;
  valid_from_utc: string;
  valid_to_utc: string | null;
  observed_at_utc: string;
}

export interface DeviceEvent {
  effective_from_utc: string;
  observed_at_utc: string;
  state: string;
  source: string;
  generation: number;
  message: string;
  incident_id: string;
  requires_attention: boolean;
  recovery_attempt: number;
}

export interface SeriesResponse {
  ok: boolean;
  from: string;
  to: string;
  max_points: number;
  latest_committed_utc: string | null;
  items: SeriesItem[];
  feedback: FeedbackInterval[];
  device_events: DeviceEvent[];
}

export interface SummaryItem {
  tag: string;
  valid_count: number;
  invalid_count: number;
  point_count: number;
  incomplete_count: number;
  mean: number | null;
  std: number | null;
  min: number | null;
  min_at_utc: string | null;
  max: number | null;
  max_at_utc: string | null;
  start_utc: string | null;
  end_utc: string | null;
}

export interface SummaryResponse {
  ok: boolean;
  from: string;
  to: string;
  items: SummaryItem[];
}

export interface TimeSelection {
  from: number;
  to: number;
}

export interface ZoomRequest {
  factor: number;
  anchor: number;
}
