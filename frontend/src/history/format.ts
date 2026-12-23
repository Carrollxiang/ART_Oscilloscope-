/**
 * 展示层纯函数（独立回放）：时间、数值、状态、缺口的中文标签与格式化。
 * 不导入实时 store/format，不参与任何业务裁决；时间按浏览器本地时区显示。
 */

export type Tone = 'ok' | 'warn' | 'danger' | 'info' | 'idle' | 'unknown';

const pad2 = (value: number): string => String(Math.abs(Math.trunc(value))).padStart(2, '0');

export function parseTime(value: string | null | undefined): number | null {
  if (typeof value !== 'string' || !value) return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
}

/** 请求参数用 UTC ISO（去掉无意义的 .000 毫秒尾巴）；服务端要求带时区。 */
export function isoUtc(ms: number): string {
  return new Date(ms).toISOString().replace(/\.000Z$/, 'Z');
}

export function fmtDateTime(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

export function fmtTime(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  const d = new Date(ms);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

export function fmtShort(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  return `${fmtDateTime(ms).slice(5)}`;
}

/** 明确标注 UTC 的完整时间，用于悬停标题与「最后提交」等关键读数。 */
export function fmtUtc(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—';
  return `${new Date(ms).toISOString().slice(0, 19).replace('T', ' ')} UTC`;
}

/** 时轴刻度：短程显示时分秒，跨日显示日期，首刻度带日期以明确跨度。 */
export function fmtAxisTick(ms: number, spanMs: number, first = false): string {
  const d = new Date(ms);
  const midnight = d.getHours() === 0 && d.getMinutes() === 0 && d.getSeconds() === 0;
  if (spanMs >= 2 * 86400e3) {
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }
  if (midnight || (first && spanMs >= 6 * 3600e3)) {
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  if (spanMs < 10 * 60e3) {
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

export function fmtDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return '0 秒';
  if (ms >= 86400e3) {
    const days = ms / 86400e3;
    return `${days >= 10 ? Math.round(days) : Math.round(days * 10) / 10} 天`;
  }
  if (ms >= 3600e3) {
    const hours = ms / 3600e3;
    return `${hours >= 10 ? Math.round(hours) : Math.round(hours * 10) / 10} 小时`;
  }
  if (ms >= 60e3) return `${Math.round(ms / 60e3)} 分钟`;
  return `${Math.max(1, Math.round(ms / 1000))} 秒`;
}

/** 浏览器显示时区与在该时刻的 UTC 偏移（例如 Asia/Shanghai (UTC+08:00)）。 */
export function displayTimezone(atMs?: number | null): string {
  let zone = '本地时区';
  try {
    zone = Intl.DateTimeFormat().resolvedOptions().timeZone || zone;
  } catch {
    /* 保留「本地时区」 */
  }
  const at = typeof atMs === 'number' && Number.isFinite(atMs) ? atMs : Date.now();
  const offset = -new Date(at).getTimezoneOffset();
  const sign = offset >= 0 ? '+' : '-';
  const abs = Math.abs(offset);
  return `${zone} (UTC${sign}${pad2(Math.floor(abs / 60))}:${pad2(abs % 60)})`;
}

/** 毫秒时间 → `<input type="datetime-local" step="1">` 可用的本地时间字符串。 */
export function msToLocalInput(ms: number): string {
  if (!Number.isFinite(ms)) return '';
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** 本地时间输入（YYYY-MM-DDTHH:mm[:ss]）→ epoch 毫秒；无效返回 null。 */
export function localInputToMs(value: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value.trim());
  if (!match) return null;
  const [, y, mo, d, h, mi, s] = match;
  const date = new Date(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s ?? '0'), 0);
  const ms = date.getTime();
  return Number.isFinite(ms) ? ms : null;
}

export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return new Intl.NumberFormat('zh-CN').format(value);
}

export function valueDigits(value: number): number {
  const abs = Math.abs(value);
  if (!Number.isFinite(abs)) return 2;
  if (abs >= 1000) return 1;
  if (abs >= 100) return 2;
  if (abs >= 1) return 3;
  if (abs >= 0.01) return 4;
  return 5;
}

export function formatNumber(value: number | null | undefined, digits?: number): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return value.toFixed(digits ?? valueDigits(value));
}

export function formatValue(value: number | null | undefined, unit: string): string {
  const text = formatNumber(value);
  if (text === '—') return text;
  return unit ? `${text} ${unit}` : text;
}

/** 坐标轴刻度：按步长保留必要小数（步长只来自 1/2/2.5/5 × 10^n）。 */
export function formatAxisValue(value: number, step: number): string {
  if (!Number.isFinite(value)) return '';
  if (!Number.isFinite(step) || step <= 0) return formatNumber(value);
  const exp = Math.floor(Math.log10(step) + 1e-9);
  const mant = step / 10 ** exp;
  let decimals = Math.max(0, -exp);
  if (Math.abs(mant - 2.5) < 1e-6 || Math.abs(mant - 1.25) < 1e-6) decimals += 1;
  decimals = Math.min(6, decimals);
  const rounded = Object.is(value, -0) ? 0 : value;
  return rounded.toFixed(decimals);
}

export interface DeviceStateDisplay {
  label: string;
  tone: Tone;
  /** 故障类：用于故障标记/事件面板强调。仍以服务端 requires_attention 为准，两者取并集。 */
  fault: boolean;
}

const DEVICE_STATES: Record<string, DeviceStateDisplay> = {
  stopped: { label: '已停止', tone: 'idle', fault: false },
  starting: { label: '启动中', tone: 'info', fault: false },
  healthy: { label: '采集正常', tone: 'ok', fault: false },
  simulating: { label: '模拟采集中', tone: 'ok', fault: false },
  reconfiguring: { label: '重配置中', tone: 'info', fault: false },
  recovering: { label: '恢复中', tone: 'warn', fault: true },
  stalled: { label: '静默断流', tone: 'danger', fault: true },
  error: { label: '设备错误', tone: 'danger', fault: true },
  fatal: { label: '严重故障', tone: 'danger', fault: true },
  stopping: { label: '停止中', tone: 'info', fault: false },
};

export function deviceStateInfo(state: string): DeviceStateDisplay {
  const key = String(state ?? '').trim().toLowerCase();
  return DEVICE_STATES[key] ?? { label: key ? `未识别状态（${key}）` : '状态未记录', tone: 'unknown', fault: false };
}

export function deviceToneClass(tone: Tone): string {
  switch (tone) {
    case 'ok':
      return 'tone-ok';
    case 'warn':
      return 'tone-warn';
    case 'danger':
      return 'tone-danger';
    case 'info':
      return 'tone-info';
    default:
      return 'tone-idle';
  }
}

export interface FeedbackStatusDisplay {
  label: string;
  tone: Tone;
}

export function feedbackStatusInfo(status: string): FeedbackStatusDisplay {
  switch (String(status ?? '').trim().toLowerCase()) {
    case 'running':
      return { label: '运行中', tone: 'ok' };
    case 'paused':
      return { label: '已暂停', tone: 'warn' };
    case 'idle':
      return { label: '空闲', tone: 'idle' };
    default:
      return { label: status ? `未识别状态（${status}）` : '状态未知', tone: 'unknown' };
  }
}

export function featureLabel(feature: string): string {
  switch (feature) {
    case 'Mean':
      return '均值 Mean';
    case 'Vpp':
      return '峰峰值 Vpp';
    case 'Vmax':
      return '最大值 Vmax';
    case 'Vmin':
      return '最小值 Vmin';
    case 'Ratio':
      return '比值 Ratio';
    case '':
      return '未记录';
    default:
      return feature;
  }
}

const GAP_KINDS: Record<string, { label: string; description: string }> = {
  queue_drop: { label: '队列丢弃', description: '记录队列溢出，部分帧未进入统计' },
  sequence_gap: { label: '序号缺口', description: '帧序号不连续或倒退' },
  acquisition_interrupt: { label: '采集中断', description: '设备离开采集状态或采集断流' },
  no_samples: { label: '无样本区间', description: '区间内没有有效测量帧，数值留空' },
  unknown_definition: { label: '未知定义', description: '版本无法匹配定义，跳过对应帧' },
  clock_jump: { label: '时钟跳变', description: '墙钟相对单调时钟发生跳变，前后分段' },
};

export const GAP_KIND_ORDER: readonly string[] = [
  'queue_drop',
  'sequence_gap',
  'acquisition_interrupt',
  'no_samples',
  'unknown_definition',
  'clock_jump',
];

export function gapKindLabel(kind: string): string {
  return GAP_KINDS[kind]?.label ?? kind;
}

export function gapKindDescription(kind: string): string {
  return GAP_KINDS[kind]?.description ?? '未识别的缺口类型';
}

export function gapKindTone(kind: string): Tone {
  switch (kind) {
    case 'acquisition_interrupt':
      return 'danger';
    case 'clock_jump':
      return 'info';
    case 'unknown_definition':
      return 'info';
    default:
      return 'warn';
  }
}

/** 把 point.quality / CSV quality_json 的已知字段翻译成只读提示。 */
export function qualityNotes(quality: unknown): string[] {
  if (!quality || typeof quality !== 'object' || Array.isArray(quality)) return [];
  const record = quality as Record<string, unknown>;
  const notes: string[] = [];
  const reasons = record.invalid_reasons;
  if (reasons && typeof reasons === 'object' && !Array.isArray(reasons)) {
    for (const [reason, count] of Object.entries(reasons as Record<string, unknown>)) {
      if (typeof count === 'number' && count > 0) notes.push(`无效原因 ${reason} × ${formatCount(count)}`);
    }
  }
  const plateau = record.plateau_exceeded;
  if (typeof plateau === 'number' && plateau > 0) notes.push(`平台检查超限 × ${formatCount(plateau)}`);
  return notes;
}
