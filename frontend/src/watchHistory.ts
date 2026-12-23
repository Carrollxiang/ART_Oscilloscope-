/**
 * 反馈观察只使用 Web 已配对、去重的测量显示点。t 与原有趋势一样是浏览器接收时间
 * (performance.now)。每个 Worker 同时记录当时可见的设定值，不用今天的设定回填历史。
 * 不读写控制器，不从这些统计量推断运行、输出许可或硬件健康。
 */
export const MINUTE = 60_000;
export const HOUR = 60 * MINUTE;
export const HISTORY_LIMIT = 8 * HOUR;

/** 时间轴使用浏览器单调时钟。秒与分钟槽对齐本机时刻，避免 12:34:55 落入标为 12:33 的槽。 */
export function intervalStart(t: number, step: number, origin = performance.timeOrigin): number {
  const offset = Math.trunc(origin) % step;
  return Math.floor((t + offset) / step) * step - offset;
}

const TICKS = [1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400];

/** 固定在整分、整点的刻度，图形缓慢左移时标签保持稳定。 */
export function timeTicks(start: number, end: number, width: number): number[] {
  const spacing = (end - start) / Math.max(2, Math.floor(width / 73));
  const step = (TICKS.find(s => s * 1000 >= spacing) ?? 14400) * 1000;
  const ticks: number[] = [];
  for (let t = intervalStart(start, step); t <= end; t += step) {
    if (t >= start) ticks.push(t);
  }
  return ticks;
}

export interface Sample {
  t: number;
  v: number;
}

export interface PlotPoint extends Sample {
  low: number;
  high: number;
  /** 同一分组内目标改变时留空，避免用单一参考线解释跨目标的平均值。 */
  target: number | null;
}

interface Minute extends PlotPoint {
  count: number;
  // 60 个秒槽，每槽保存均值、最小、最大与当时目标。空槽保留 NaN。
  seconds: Float64Array;
}

export interface Observation {
  count: number;
  mean: number;
  sigma: number | null;
  first: number;
  last: number;
}

/** 单次遍历连续显示点。一个样本不宣称波动为零。 */
export function summarize(points: readonly Sample[], since: number): Observation | null {
  let mean = 0, m2 = 0, count = 0, first = 0, last = 0;
  for (let i = points.length - 1; i >= 0; --i) {
    const { t, v } = points[i];
    if (t < since) break;
    if (!Number.isFinite(t) || !Number.isFinite(v)) continue;
    if (!count) last = t;
    first = t;
    const d = v - mean;
    mean += d / ++count;
    m2 += d * (v - mean);
  }
  return count ? { count, mean, first, last, sigma: count > 1 ? Math.sqrt(Math.max(0, m2 / count)) : null } : null;
}

export class WatchHistory {
  readonly minutes: Minute[] = [];
  private secondCount = 0;
  private second = -Infinity;
  private currentTarget: number | null = null;
  private breakBefore = -Infinity;
  last = -Infinity;

  readonly tag: string;
  readonly version: number;
  constructor(tag: string, version: number) {
    this.tag = tag;
    this.version = version;
  }

  /** 变更目标、断流或收到无效读数时，不把之前的点当作当前短窗统计。 */
  interrupt(): void {
    this.breakBefore = Infinity;
  }

  setTarget(target: number): void {
    if (this.currentTarget !== target) {
      this.currentTarget = target;
      this.interrupt();
    }
  }

  append(t: number, v: number, target: number): void {
    this.setTarget(target);
    if (this.breakBefore === Infinity) this.breakBefore = t;
    this.last = t;
    const start = intervalStart(t, MINUTE);
    let bin = this.minutes[this.minutes.length - 1];
    if (!bin || start > bin.t) {
      bin = { t: start, v, low: v, high: v, target, count: 0, seconds: new Float64Array(240).fill(NaN) };
      this.minutes.push(bin);
      while (this.minutes[0].t < start - HISTORY_LIMIT) this.minutes.shift();
    }
    bin.v += (v - bin.v) / ++bin.count;
    bin.low = Math.min(v, bin.low);
    bin.high = Math.max(v, bin.high);
    if (target !== bin.target) bin.target = null;

    const sec = intervalStart(t, 1000);
    const i = (sec - start) / 1000 * 4;
    const data = bin.seconds;
    if (this.second !== sec) {
      this.second = sec;
      this.secondCount = 1;
      data[i] = data[i + 1] = data[i + 2] = v;
      data[i + 3] = target;
    } else {
      data[i] += (v - data[i]) / ++this.secondCount;
      data[i + 1] = Math.min(data[i + 1], v);
      data[i + 2] = Math.max(data[i + 2], v);
      if (data[i + 3] !== target) data[i + 3] = NaN;
    }
  }

  /** 短窗复用 TrendSeries 的有界原始显示点，不复制另一份逐帧历史。 */
  recent(points: readonly Sample[], now: number): Observation | null {
    if (this.last < now - MINUTE || this.breakBefore === Infinity) return null;
    return summarize(points, Math.max(this.breakBefore, now - MINUTE));
  }

  seconds(start: number, end: number): PlotPoint[] {
    const result: PlotPoint[] = [];
    for (let j = this.minutes.length - 1; j >= 0; --j) {
      const bin = this.minutes[j];
      if (bin.t + MINUTE <= start) break;
      if (bin.t > end) continue;
      for (let i = 59; i >= 0; --i) {
        const t = bin.t + i * 1000;
        const k = i * 4;
        const a = bin.seconds;
        if (t < start || t > end || !Number.isFinite(a[k])) continue;
        result.push({ t, v: a[k], low: a[k + 1], high: a[k + 2], target: Number.isFinite(a[k + 3]) ? a[k + 3] : null });
      }
    }
    return result.reverse();
  }
}

export function asPoints(points: readonly Sample[], since: number, target: number | null): PlotPoint[] {
  const values: PlotPoint[] = [];
  for (let i = points.length - 1; i >= 0 && points[i].t >= since; i--) {
    const { t, v } = points[i];
    values.push({ t, v, low: v, high: v, target });
  }
  return values.reverse();
}
