/** 桌面工作区的选择、定位与只读关联。业务事实仍只取自 store。 */
import { computed, nextTick, reactive } from 'vue';
import { isRatioFeature } from './drafts';
import { channelLabel } from './format';
import {
  activeSpecs, historyFor, locateMeasurement, scope, selectMeasurementTag, trendFor,
} from './store';
import type { FeedbackLiveWorkerDto, MeasurementSpecDto } from './types';
import { MINUTE } from './watchHistory';

export type Page = 'watch' | 'scope';
export type Tool = 'device' | 'measurements' | 'feedback' | 'config' | 'trends' | 'status';
export const pageTitles: Record<Page, string> = { watch: '反馈监控', scope: '波形诊断' };
export const toolTitles: Record<Tool, string> = {
  device: '采集设置',
  measurements: '测量编辑',
  feedback: '反馈任务管理',
  config: '配置文件',
  trends: '多路趋势',
  status: '运行详情',
};

export const desk = reactive({
  page: 'watch' as Page,
  tool: null as Tool | null,
  workerId: '',
  hoveredTag: '',
  dark: false,
  hours: 8,
  // 仅用于观察的可调参考线，单位 mV。0 关闭该提示，绝不写入 PID 或设备。
  biasGuide: 10,
  sigmaGuide: 3,
});

export const workers = computed(() => scope.state?.feedback.known ? scope.state.feedback.workers ?? [] : []);
export const specsByTag = computed(() => new Map(activeSpecs.value.map(spec => [spec.tag, spec])));
export const subscriptions = computed(() => {
  const links = new Map<string, FeedbackLiveWorkerDto[]>();
  for (const w of workers.value) {
    const group = links.get(w.measurement_key) ?? [];
    group.push(w);
    links.set(w.measurement_key, group);
  }
  return links;
});

const labels = computed(() => new Map(scope.measurementDraft.map(row => [row.spec.tag.trim(), row.name.trim()])));
export function displayName(tag: string): string {
  return labels.value.get(tag) || tag;
}

export function sourceText(spec: MeasurementSpecDto | undefined): string {
  if (!spec) return '未找到生效测量';
  if (isRatioFeature(spec.feature)) return spec.numerator_tag + ' / ' + spec.denominator_tag;
  return channelLabel(spec.channel) + ' · ' + spec.start_ms + '–' + (spec.end_ms || '帧尾') + ' ms';
}

export const workerFocus = computed(() => workers.value.find(w => w.worker_id === desk.workerId) ?? workers.value[0]);
export const connected = computed(() =>
  scope.wsStatus === 'open' && scope.state?.running === true && !scope.stateError,
);

export function statusText(status: string): string {
  return ({ running: '运行', paused: '暂停', idle: '空闲' } as Record<string, string>)[status] ?? '未知';
}

export const watchRows = computed(() => {
  const now = scope.nowPerf;
  return workers.value.map(worker => {
    const tag = worker.measurement_key;
    const spec = specsByTag.value.get(tag);
    const ratio = !!spec && isRatioFeature(spec.feature);
    const recent = connected.value && spec ? historyFor(worker.worker_id)?.recent(trendFor(tag)?.points ?? [], now) : null;
    const delta = recent ? recent.mean - worker.preset_value : null;
    // 统计只描述当前页面观察到的测量点；没有足够样本时不作稳定性判断。
    const compare = !ratio && !!recent && recent.count > 1 && worker.status === 'running';
    return {
      worker, spec, ratio, recent, delta,
      biased: compare && desk.biasGuide > 0 && Math.abs(delta ?? 0) * 1000 >= desk.biasGuide,
      noisy: compare && desk.sigmaGuide > 0 && (recent?.sigma ?? 0) * 1000 >= desk.sigmaGuide,
      paused: worker.status === 'paused',
      issue: !!worker.sender_error || !spec || !['running', 'paused', 'idle'].includes(worker.status),
      missing: connected.value && worker.status === 'running' && !recent,
    };
  });
});

export type WatchRow = typeof watchRows.value[number];
export const focusRow = computed(() =>
  watchRows.value.find(row => row.worker.worker_id === desk.workerId) ?? watchRows.value[0],
);
export const problemLabels = {
  issue: '异常', biased: '偏离', noisy: '波动', paused: '已暂停', missing: '无近期测量',
} as const;
export type Problem = keyof typeof problemLabels;
export const problems = Object.keys(problemLabels) as Problem[];
export const issueGroups = computed(() => {
  if (!connected.value) return [];
  // 监控页从当前显示的任务继续，其他页面首次定位从组内第一项开始。
  const current = desk.page === 'watch' && !desk.tool ? focusRow.value : undefined;
  return problems.flatMap(key => {
    const rows = watchRows.value.filter(row => row[key]);
    if (!rows.length) return [];
    const pos = current ? rows.indexOf(current) : -1;
    const nextId = rows[(pos + 1) % rows.length].worker.worker_id;
    return [{ key, label: problemLabels[key], count: rows.length, nextId }];
  });
});

export function goToWorker(id: string): void {
  desk.workerId = id;
  showPage('watch');
  void nextTick(() => document.querySelector('.watch-row[aria-pressed=true]')?.scrollIntoView({ block: 'nearest' }));
}

export function selectActive(tag: string, zoom = false, arrange = false): void {
  const spec = specsByTag.value.get(tag);
  if (!spec) return;
  selectMeasurementTag(tag, 'active', arrange);
  if (zoom && !isRatioFeature(spec.feature)) locateMeasurement(tag);
  const links = subscriptions.value.get(tag) ?? [];
  if (links.length && !links.some(w => w.worker_id === desk.workerId)) desk.workerId = links[0].worker_id;
}

export function showPage(page: Page, zoom = false, focusTag?: string): void {
  // 只有从反馈监控直接进入波形诊断时才自动选择 Worker 和常用通道。
  // 从工具页退出沿用用户正在核对的测量及通道，显式定位优先使用传入标签。
  const fromBoard = desk.page === 'watch' && !desk.tool;
  desk.page = page;
  desk.tool = null;
  desk.hoveredTag = '';
  scope.windowEditUnlocked = false;
  if (page === 'scope') {
    const tag = focusTag ?? (fromBoard ? workerFocus.value?.measurement_key : scope.selectedMeasurementTag);
    if (tag && specsByTag.value.has(tag)) selectActive(tag, zoom, fromBoard);
    else selectMeasurementTag(null);
  }
  window.scrollTo({ top: 0, behavior: 'instant' });
}

export function openTool(tool: Tool): void {
  if (desk.tool === tool) {
    showPage(desk.page);
    return;
  }
  scope.windowEditUnlocked = false;
  desk.tool = tool;
  desk.hoveredTag = '';
  window.scrollTo({ top: 0, behavior: 'instant' });
  if (tool === 'feedback' && workerFocus.value) desk.workerId = workerFocus.value.worker_id;
}

/** 最近 60 秒与长窗使用同一个浏览器单调时钟。 */
export function clockText(t: number, seconds = false): string {
  const date = new Date(performance.timeOrigin + t);
  return [date.getHours(), date.getMinutes(), ...(seconds ? [date.getSeconds()] : [])]
    .map(n => String(n).padStart(2, '0')).join(':');
}

export function usableMinute(t: number | null, start: number, end: number): t is number {
  return t !== null && t + MINUTE > start && t <= end;
}
