/** 展示层纯函数：状态中文标签、颜色、数值/时间格式化。不参与业务裁决。 */

export type Tone = 'ok' | 'warn' | 'danger' | 'info' | 'idle' | 'unknown';

export interface StateInfo {
  /** 后端原始 state（小写），未知时为空串。 */
  raw: string;
  /** 例如 STOPPED。 */
  code: string;
  /** 中文说明，例如 已停止 · 等待启动。 */
  label: string;
  tone: Tone;
}

const STATE_INFO: Record<string, { label: string; tone: Tone }> = {
  stopped: { label: '已停止 · 等待启动', tone: 'idle' },
  starting: { label: '启动中', tone: 'info' },
  healthy: { label: '采集正常', tone: 'ok' },
  simulating: { label: '模拟采集中', tone: 'ok' },
  reconfiguring: { label: '重配置中', tone: 'info' },
  recovering: { label: '恢复中', tone: 'warn' },
  stalled: { label: '静默断流', tone: 'danger' },
  error: { label: '设备错误', tone: 'danger' },
  fatal: { label: '严重故障', tone: 'danger' },
  stopping: { label: '停止中', tone: 'info' },
};

/** 设备状态标签。未知状态绝不默认为健康或空闲。 */
export function describeDeviceState(known: boolean, state: string): StateInfo {
  const raw = typeof state === 'string' ? state : '';
  if (!known) {
    return { raw, code: 'UNKNOWN', label: '状态未知（未获服务端确认）', tone: 'unknown' };
  }
  const key = raw.trim().toLowerCase();
  const meta = STATE_INFO[key];
  if (!meta) {
    return {
      raw,
      code: raw ? raw.toUpperCase() : 'UNKNOWN',
      label: '未识别状态（不视为健康或空闲）',
      tone: 'unknown',
    };
  }
  return { raw, code: key.toUpperCase(), label: meta.label, tone: meta.tone };
}

/** 设备处于“采集应当持续出帧”的状态。仅用于波形空态文案，不用于判故障。 */
export function deviceMayProduceFrames(info: StateInfo): boolean {
  return info.raw.trim().toLowerCase() === 'healthy' || info.raw.trim().toLowerCase() === 'simulating';
}

/** 设备状态是否属于明确故障类（仅用于波形画布的过期提示色）。 */
export function deviceFaultTone(info: StateInfo): boolean {
  return info.tone === 'danger';
}

export const CHANNEL_COUNT = 16;

/** 16 路通道配色：避免只用颜色传达信息，图例同时给出 CH 文本与线形。 */
export const CHANNEL_COLORS: readonly string[] = [
  '#5cc8ff',
  '#ffb454',
  '#53e0a5',
  '#ff7aa8',
  '#61e2c6',
  '#ff8a5c',
  '#c8adff',
  '#f6e05e',
  '#8ab4ff',
  '#f78fb3',
  '#a3e635',
  '#fb923c',
  '#67e8f9',
  '#c084fc',
  '#fca5a5',
  '#93c5fd',
];

export function channelColor(channel: number): string {
  if (!Number.isInteger(channel) || channel < 0 || channel >= CHANNEL_COLORS.length) {
    return '#9fb3c8';
  }
  return CHANNEL_COLORS[channel];
}

/** 0-based 通道号 → CH1…CH16。 */
export function channelLabel(channel: number): string {
  return `CH${channel + 1}`;
}

export function channelOptionLabel(channel: number): string {
  return `${channelLabel(channel)} · ai${channel}`;
}

export function sourceLabel(source: string): string {
  switch (String(source ?? '').toLowerCase()) {
    case 'simulator':
      return '模拟器';
    case 'art':
      return 'ART 设备';
    case 'unknown':
      return '未知来源';
    case '':
      return '未知来源';
    default:
      return String(source);
  }
}

export function modeInfo(mock: boolean | null): { code: string; label: string; tone: Tone } {
  if (mock === true) return { code: 'MOCK', label: '模拟模式', tone: 'info' };
  if (mock === false) return { code: 'REAL', label: '真实 ART 模式', tone: 'warn' };
  return { code: 'UNKNOWN', label: '模式未知', tone: 'unknown' };
}

export function acquisitionModeLabel(mode: string): string {
  switch (mode) {
    case 'continuous':
      return '连续';
    case 'finite':
      return '有限';
    default:
      return mode ? `未识别（${mode}）` : '—';
  }
}

export function terminalLabel(value: string): string {
  switch (value) {
    case 'NRSE':
      return 'NRSE（参考单端）';
    case 'RSE':
      return 'RSE（参考单端接地）';
    case 'DIFFERENTIAL':
      return 'DIFFERENTIAL（差分）';
    case 'PSEUDODIFFERENTIAL':
      return 'PSEUDODIFFERENTIAL（伪差分）';
    case 'DEFAULT':
      return 'DEFAULT（默认）';
    default:
      return value || '—';
  }
}

export function slopeLabel(value: string): string {
  switch (value) {
    case 'rising':
      return '上升沿';
    case 'falling':
      return '下降沿';
    default:
      return value || '—';
  }
}

export function configSourceLabel(source: string): string {
  switch (source) {
    case 'user':
      return '用户配置';
    case 'default':
      return '项目默认配置';
    case 'file':
      return '本地文件（未保存）';
    case 'missing':
      return '未找到配置文件';
    default:
      return source ? `未知来源（${source}）` : '尚未读取';
  }
}

export function feedbackSourceLabel(source: string): string {
  switch (source) {
    case 'user':
      return '用户配置段';
    case 'default':
      return '项目默认段';
    case 'file':
      return '文件中的反馈段';
    case 'none':
      return '无反馈段';
    default:
      return source || '—';
  }
}

/** 连续刷新的探针读数可保留尾零。极小/极大值仍使用科学计数法。 */
export function formatNumber(value: unknown, digits = 4, mode: 'compact' | 'fixed' = 'compact'): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  const abs = Math.abs(value);
  if (abs !== 0 && (abs < 10 ** -digits || abs >= 1e7)) {
    return value.toExponential(3);
  }
  if (mode === 'fixed') return value.toFixed(digits);
  if (Number.isInteger(value)) return String(value);
  return value.toFixed(digits).replace(/\.?0+$/, '');
}

export function formatReading(value: unknown, feature: string, mode: 'compact' | 'fixed' = 'compact'): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  const unit = String(feature ?? '').trim().toLowerCase() === 'ratio' ? '' : ' V';
  const abs = Math.abs(value);
  const digits = abs !== 0 && abs < 0.01 ? 6 : 4;
  return `${formatNumber(value, digits, mode)}${unit}`;
}

export function formatMs(value: number): string {
  if (!Number.isFinite(value)) return '—';
  return `${formatNumber(value, 3)} ms`;
}

export function formatSeconds(value: number, digits = 3): string {
  if (!Number.isFinite(value)) return '—';
  return `${formatNumber(value, digits)} s`;
}

export function formatAgeSeconds(ageS: number | null | undefined): string {
  if (typeof ageS !== 'number' || !Number.isFinite(ageS)) return '—';
  if (ageS < 1) return `${Math.round(ageS * 1000)} ms`;
  return `${ageS.toFixed(2)} s`;
}

export function formatClock(epochMs: number | null | undefined): string {
  if (typeof epochMs !== 'number' || !Number.isFinite(epochMs)) return '—';
  const d = new Date(epochMs);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatDateTime(epochMs: number | null | undefined): string {
  if (typeof epochMs !== 'number' || !Number.isFinite(epochMs)) return '—';
  const d = new Date(epochMs);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function shortId(id: string, length = 8): string {
  const text = String(id ?? '');
  if (text.length <= length) return text;
  return `${text.slice(0, length)}…`;
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message || error.name;
  if (typeof error === 'string') return error;
  try {
    return JSON.stringify(error);
  } catch {
    return String(error);
  }
}
