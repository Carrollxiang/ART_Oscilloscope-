<script setup lang="ts">
/**
 * 反馈面板（第二阶段完整编辑与操作）：
 *  - 实时状态来自 state.feedback：known:false 明确显示未知，不伪装空闲；展示运行/暂停/空闲、
 *    目标值/实际值/误差 std/计数、frames/跳过/合并、stop_reason、sender_error、pid_revision、链路/目标；
 *  - 完整编辑数据来自 GET /api/feedback（PID 10 项 + target + pid_revision）；state.feedback 的
 *    worker 集合 / pid_revision 变化或命令成功后自动刷新；
 *  - 新增：从 active measurement tags 选择，自动生成未占用 wN，链路 none/AD9910/RTMQ/DAC，完整目标字段；
 *  - 编辑：PID 先 PUT（expected=打开时 revision），成功刷新后再 PUT target（expected=最新 revision）；
 *    PID 失败/刷新失败不提交 target；仅改 target 用打开时 revision；旧版本冲突显示原因、不覆盖运行时；
 *  - 暂停立即发送；恢复（带真实目标明确“人工放行/恢复输出”）、目标变更、移除需自定义确认；resume 回执
 *    不把 worker 当 running/已许可，始终以后续 state.feedback 为准；
 *  - 失败/超时/未知不假成功、不自动重试；未知只重读 state 与 GET /api/feedback。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import {
  desk, displayName, goToWorker, openTool, selectActive, showPage, sourceText, specsByTag, workers as liveWorkers,
} from '../workspace';
import { asPoints, MINUTE } from '../watchHistory';
import HistoryChart from './HistoryChart.vue';
import { cloneJson, isRatioFeature } from '../drafts';
import {
  DEFAULT_PID_CONFIG,
  activeSpecs,
  feedbackRevisionSignature,
  addFeedbackWorker,
  applyFeedbackEdit,
  dismissFeedbackCommand,
  feedbackEditWorker,
  pauseFeedbackWorker,
  refreshFeedbackList,
  removeFeedbackWorker,
  resumeFeedbackWorker,
  scope,
  trendFor,
} from '../store';
import type {
  FeedbackEditWorkerDto,
  FeedbackLiveWorkerDto,
  PidConfigDto,
  TargetDto,
} from '../types';
import { formatClock, formatNumber, type Tone } from '../format';

/* ── 表单模型与默认值（默认值按旧 Qt 行为） ─────────────── */

type PidFieldKey = keyof PidConfigDto;
type PidForm = Record<PidFieldKey, string>;

interface PidFieldMeta {
  key: PidFieldKey;
  testid: string;
  label: string;
  unit: string;
  step: string;
  hint: string;
}

const PID_FIELD_META: ReadonlyArray<PidFieldMeta> = [
  { key: 'preset_value', testid: 'preset', label: '目标值', unit: 'V', step: '0.01', hint: 'PID 设定值（反馈误差 = preset - 实际值）；范围 -1000–1000。' },
  { key: 'kp', testid: 'kp', label: 'Kp 比例系数', unit: '', step: '0.001', hint: '范围 -10000–10000，默认 0.03。' },
  { key: 'ki', testid: 'ki', label: 'Ki 积分系数', unit: '', step: '0.001', hint: '范围 -10000–10000；0 = 无积分。' },
  { key: 'kd', testid: 'kd', label: 'Kd 微分系数', unit: '', step: '0.001', hint: '范围 -10000–10000；0 = 无微分。' },
  { key: 'i_limit', testid: 'i-limit', label: '积分限幅', unit: '', step: '0.01', hint: '范围 0–1000，默认 0.1。' },
  { key: 'output_limit', testid: 'output-limit', label: '输出限幅', unit: '', step: '0.01', hint: '范围 0–1000，默认 0.1。' },
  { key: 'window_size', testid: 'window-size', label: '误差窗口', unit: '帧', step: '1', hint: '1–10000 的整数，默认 10。' },
  { key: 'deadband', testid: 'deadband', label: '死区', unit: '', step: '0.001', hint: '|误差| < 死区时输出为空；范围 0–1000，默认 0。' },
  { key: 'max_error_ratio', testid: 'max-error-ratio', label: '单帧误差保护', unit: '', step: '0.05', hint: '0–1 的有限数；|误差|/|目标| 超限跳过该帧（0 = 禁用；目标为 0 时跳过）。默认 0.30。' },
  { key: 'trend_window', testid: 'trend-window', label: '趋势检查窗口', unit: '', step: '1', hint: '0–1000 的整数；每 N 次检查误差趋势，变差则自动暂停（0 = 禁用）。默认 5。' },
];

function defaultPidForm(): PidForm {
  return {
    preset_value: String(DEFAULT_PID_CONFIG.preset_value),
    kp: String(DEFAULT_PID_CONFIG.kp),
    ki: String(DEFAULT_PID_CONFIG.ki),
    kd: String(DEFAULT_PID_CONFIG.kd),
    i_limit: String(DEFAULT_PID_CONFIG.i_limit),
    output_limit: String(DEFAULT_PID_CONFIG.output_limit),
    window_size: String(DEFAULT_PID_CONFIG.window_size),
    deadband: String(DEFAULT_PID_CONFIG.deadband),
    max_error_ratio: String(DEFAULT_PID_CONFIG.max_error_ratio),
    trend_window: String(DEFAULT_PID_CONFIG.trend_window),
  };
}

function pidFormFromConfig(config: PidConfigDto): PidForm {
  const form = defaultPidForm();
  for (const meta of PID_FIELD_META) {
    const value = config[meta.key];
    form[meta.key] = typeof value === 'number' && Number.isFinite(value) ? String(value) : form[meta.key];
  }
  return form;
}

type Chain = 'none' | 'ad9910' | 'rtmq' | 'dac';

interface TargetForm {
  chain: Chain;
  ad9910: { ip: string; port: string; device_id: string; profile: string };
  rtmq: { ip: string; port: string; card_index: string; sbg_channel: string };
  dac: { ip: string; port: string; scale: string };
}

/** 目标默认值按旧 Qt FeedbackDialog：AD9910 192.168.1.100:3251 / 0x0D11 / profile 0；
 *  RTMQ 192.168.1.100:18861 / 板卡 0 / 边带 0；DAC 端口 18863 / scale 1.0（IP 需填写，placeholder 192.168.1.58）。 */
function defaultTargetForm(): TargetForm {
  return {
    chain: 'none',
    ad9910: { ip: '192.168.1.100', port: '3251', device_id: '0x0D11', profile: '0' },
    rtmq: { ip: '192.168.1.100', port: '18861', card_index: '0', sbg_channel: '0' },
    dac: { ip: '', port: '18863', scale: '1.0' },
  };
}

function hexDeviceId(value: number): string {
  const safe = Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;
  return `0x${safe.toString(16).toUpperCase().padStart(4, '0')}`;
}

function targetFormFromDto(target: TargetDto | null): TargetForm {
  const form = defaultTargetForm();
  if (!target) {
    form.chain = 'none';
    return form;
  }
  if (target.type === 'Ad9910Target') {
    form.chain = 'ad9910';
    form.ad9910 = {
      ip: target.ip ?? '',
      port: String(target.port ?? 3251),
      device_id: hexDeviceId(target.device_id ?? 0),
      profile: String(target.profile ?? 0),
    };
  } else if (target.type === 'RtmqTarget') {
    form.chain = 'rtmq';
    form.rtmq = {
      ip: target.ip ?? '',
      port: String(target.port ?? 18861),
      card_index: String(target.card_index ?? 0),
      sbg_channel: String(target.sbg_channel ?? 0),
    };
  } else {
    form.chain = 'dac';
    form.dac = {
      ip: target.ip ?? '',
      port: String(target.port ?? 18863),
      scale: String(target.scale ?? 1),
    };
  }
  return form;
}

function chainLabel(chain: string): string {
  switch (chain) {
    case 'ad9910':
      return 'AD9910';
    case 'rtmq':
      return 'RTMQ';
    case 'dac':
      return 'DAC';
    case 'none':
    case '':
      return '无目标';
    default:
      return chain;
  }
}

function targetTextFromDto(target: TargetDto | null): string {
  if (!target) return '无目标（仅测试，不产生真实输出）';
  if (target.type === 'Ad9910Target') {
    return `AD9910 ${target.ip}:${target.port} · device_id ${hexDeviceId(target.device_id ?? 0)} · profile ${target.profile ?? 0}`;
  }
  if (target.type === 'RtmqTarget') {
    return `RTMQ ${target.ip}:${target.port} · card_index ${target.card_index ?? 0} · sbg_channel ${target.sbg_channel ?? 0}`;
  }
  return `DAC ${target.ip}:${target.port} · scale ${formatNumber(target.scale ?? 1, 4)}`;
}

/* ── 校验（客户端提示；业务合法性仍由后端权威） ─────────── */

type ParseResult<T> = { ok: true; value: T } | { ok: false; errors: string[] };

function parsePidForm(form: PidForm): ParseResult<PidConfigDto> {
  const errors: string[] = [];
  const values: Partial<Record<PidFieldKey, number>> = {};
  for (const meta of PID_FIELD_META) {
    const raw = (form[meta.key] ?? '').trim();
    if (raw === '') {
      errors.push(`${meta.label} 不能为空。`);
      continue;
    }
    const number = Number(raw);
    if (!Number.isFinite(number)) {
      errors.push(`${meta.label} 须为有限数（当前：${raw}）。`);
      continue;
    }
    values[meta.key] = number;
  }
  if (errors.length > 0) return { ok: false, errors };
  const config = values as PidConfigDto;
  if (!Number.isInteger(config.window_size) || config.window_size < 1 || config.window_size > 10000) {
    errors.push('误差窗口 window_size 须为 1–10000 的整数。');
  }
  if (!Number.isInteger(config.trend_window) || config.trend_window < 0 || config.trend_window > 1000) {
    errors.push('趋势检查窗口 trend_window 须为 0–1000 的整数。');
  }
  if (config.max_error_ratio < 0 || config.max_error_ratio > 1) {
    errors.push('单帧误差保护 max_error_ratio 须为 0–1 的有限数。');
  }
  if (config.i_limit < 0) errors.push('积分限幅 i_limit 须为非负有限数。');
  if (config.output_limit < 0) errors.push('输出限幅 output_limit 须为非负有限数。');
  if (config.deadband < 0) errors.push('死区 deadband 须为非负有限数。');
  // 与旧 Qt FeedbackDialog 的 spinbox 范围对齐（仅前端提示/校验；业务合法性仍以后端权威为准）。
  if (config.preset_value < -1000 || config.preset_value > 1000) {
    errors.push('目标值 preset_value 须在 -1000–1000 范围内（旧 UI 约束）。');
  }
  for (const [key, label] of [
    ['kp', 'Kp'],
    ['ki', 'Ki'],
    ['kd', 'Kd'],
  ] as const) {
    if (config[key] < -10000 || config[key] > 10000) {
      errors.push(`${label} 须在 -10000–10000 范围内（旧 UI 约束）。`);
    }
  }
  if (config.i_limit > 1000) errors.push('积分限幅 i_limit 须在 0–1000 范围内（旧 UI 约束）。');
  if (config.output_limit > 1000) errors.push('输出限幅 output_limit 须在 0–1000 范围内（旧 UI 约束）。');
  if (config.deadband > 1000) errors.push('死区 deadband 须在 0–1000 范围内（旧 UI 约束）。');
  if (errors.length > 0) return { ok: false, errors };
  return { ok: true, value: config };
}

function parseInteger(raw: string, label: string, min: number, max: number, errors: string[]): number | null {
  const text = raw.trim();
  if (text === '') {
    errors.push(`${label} 不能为空。`);
    return null;
  }
  const value = Number(text);
  if (!Number.isFinite(value) || !Number.isInteger(value) || value < min || value > max) {
    errors.push(`${label} 须为 ${min}–${max} 的整数。`);
    return null;
  }
  return value;
}

function parseTargetForm(form: TargetForm): ParseResult<TargetDto | null> {
  const errors: string[] = [];
  if (form.chain === 'none') return { ok: true, value: null };
  if (form.chain === 'ad9910') {
    const ip = form.ad9910.ip.trim();
    if (!ip) errors.push('AD9910 目标的 IP 不能为空。');
    const port = parseInteger(form.ad9910.port, 'AD9910 端口', 1, 65535, errors);
    const profile = parseInteger(form.ad9910.profile, 'AD9910 Profile', 0, 7, errors);
    let deviceId: number | null = null;
    const rawHex = form.ad9910.device_id.trim();
    if (rawHex === '') {
      errors.push('AD9910 Device ID（十六进制）不能为空。');
    } else {
      const hex = rawHex.replace(/^0x/i, '');
      if (!/^[0-9a-fA-F]+$/.test(hex)) {
        errors.push('AD9910 Device ID 须为十六进制输入（如 0x0D11）。');
      } else {
        const parsed = Number.parseInt(hex, 16);
        if (!Number.isFinite(parsed) || parsed < 0 || parsed > 0xffffffff) {
          errors.push('AD9910 Device ID 须为 0–0xFFFFFFFF 的十六进制数。');
        } else {
          deviceId = parsed;
        }
      }
    }
    if (errors.length || port === null || profile === null || deviceId === null) return { ok: false, errors };
    return {
      ok: true,
      value: { type: 'Ad9910Target', ip, port, device_id: deviceId, profile },
    };
  }
  if (form.chain === 'rtmq') {
    const ip = form.rtmq.ip.trim();
    if (!ip) errors.push('RTMQ 目标的 IP 不能为空。');
    const port = parseInteger(form.rtmq.port, 'RTMQ 端口', 1, 65535, errors);
    const cardIndex = parseInteger(form.rtmq.card_index, 'RTMQ 板卡号 card_index', 0, 255, errors);
    const sbgChannel = parseInteger(form.rtmq.sbg_channel, 'RTMQ 边带通道 sbg_channel', 0, 255, errors);
    if (errors.length || port === null || cardIndex === null || sbgChannel === null) return { ok: false, errors };
    return {
      ok: true,
      value: { type: 'RtmqTarget', ip, port, card_index: cardIndex, sbg_channel: sbgChannel },
    };
  }
  const ip = form.dac.ip.trim();
  if (!ip) errors.push('DAC 目标的 IP 不能为空（默认占位 192.168.1.58，请按现场填写）。');
  const port = parseInteger(form.dac.port, 'DAC 端口', 1, 65535, errors);
  const scaleRaw = form.dac.scale.trim();
  const scale = Number(scaleRaw);
  if (scaleRaw === '' || !Number.isFinite(scale)) errors.push('DAC scale 须为有限数。');
  else if (scale < -1000 || scale > 1000) errors.push('DAC scale 须在 -1000–1000 范围内（旧 UI 约束）。');
  if (errors.length || port === null || !Number.isFinite(scale)) return { ok: false, errors };
  return { ok: true, value: { type: 'DACTarget', ip, port, scale } };
}

function pidFormDiffers(form: PidForm, baseline: PidConfigDto): boolean {
  for (const meta of PID_FIELD_META) {
    const raw = (form[meta.key] ?? '').trim();
    if (raw === '') return true;
    const value = Number(raw);
    if (!Number.isFinite(value) || value !== baseline[meta.key]) return true;
  }
  return false;
}

/* ── 实时状态与编辑数据合并视图 ───────────────────────── */

const feedbackKnown = computed(() => scope.state?.feedback?.known === true);
const editData = computed(() => scope.feedbackEdit);
const editReady = computed(() => editData.value.loaded && !editData.value.loading);
const busy = computed(() => scope.feedbackCommand.phase === 'pending');
const command = computed(() => scope.feedbackCommand);

/** 成功回执自动收起的延迟：足够读完摘要，但不再长期占用底部空间。失败/未知不自动收起。 */
const RECEIPT_AUTO_DISMISS_MS = 8000;
let receiptTimer: ReturnType<typeof setTimeout> | null = null;

function clearReceiptTimer() {
  if (receiptTimer !== null) {
    clearTimeout(receiptTimer);
    receiptTimer = null;
  }
}

/** 手动关闭终态回执（等待回执期间按钮禁用，不隐藏进行中的请求）。 */
function onDismissReceipt() {
  clearReceiptTimer();
  dismissFeedbackCommand();
}

watch(
  () => [command.value.phase, command.value.action, command.value.workerId, command.value.requestId] as const,
  () => {
    clearReceiptTimer();
    if (command.value.phase !== 'ok') return;
    receiptTimer = setTimeout(() => {
      receiptTimer = null;
      // 只收起仍是同一条成功回执的提示；期间出现新回执则由新阶段自己处理。
      if (command.value.phase === 'ok') dismissFeedbackCommand();
    }, RECEIPT_AUTO_DISMISS_MS);
  },
  { immediate: true },
);
onBeforeUnmount(clearReceiptTimer);
const activeTags = computed(() => activeSpecs.value.map((spec) => spec.tag).filter((tag) => tag.trim() !== ''));

interface WorkerCardView {
  workerId: string;
  live: FeedbackLiveWorkerDto;
  edit: FeedbackEditWorkerDto | null;
  status: string;
  measurementKey: string;
  pidRevision: number;
  targetText: string;
  targetIsReal: boolean;
  stopReason: string;
  senderError: string;
  pid: PidConfigDto;
}

const cards = computed<WorkerCardView[]>(() => {
  // 状态帧和参数 GET 会交错到达。只按实时任务建索引，避免已移除任务或旧目标继续显示。
  const edits = new Map(scope.feedbackEdit.workers.map(w => [w.worker_id, w]));
  return liveWorkers.value.map(live => {
    const current = edits.get(live.worker_id);
    const edit = current?.pid_revision === live.pid_revision ? current : null;
    const liveChain = live.chain_type === 'none' ? '' : live.chain_type;
    const targetIsReal = edit ? edit.target !== null : Boolean(liveChain || live.target_info);
    const targetText = edit
      ? targetTextFromDto(edit.target)
      : liveChain
        ? `${chainLabel(liveChain)}${live.target_info ? ` · ${live.target_info}` : ''}`
        : '无目标（仅测试，不产生真实输出）';
    return {
      workerId: live.worker_id,
      live,
      edit,
      status: live.status,
      measurementKey: live.measurement_key,
      pidRevision: live.pid_revision,
      targetText,
      targetIsReal,
      stopReason: live.stop_reason,
      senderError: live.sender_error,
      pid: edit?.pid_config ?? live,
    };
  });
});

function statusText(status: string): string {
  switch (status) {
    case 'running':
      return '运行中';
    case 'paused':
      return '已暂停';
    case 'idle':
      return '空闲';
    default:
      return status ? `未识别（${status}）` : '未知';
  }
}

function statusTone(status: string): Tone {
  switch (status) {
    case 'running':
      return 'ok';
    case 'paused':
      return 'warn';
    case 'idle':
      return 'idle';
    default:
      return 'unknown';
  }
}

function pauseReasonText(card: WorkerCardView): string {
  if (card.status === 'paused') return card.targetIsReal
    ? '真实目标需人工放行，设备健康、帧时效及测量版本仍须通过服务端检查。'
    : '请人工恢复任务，运行情况以服务端状态为准。';
  if (card.status === 'idle') return '任务空闲，尚未启动或未获许可。';
  return '';
}

/* ── 新增表单 ─────────────────────────────────────────── */

const addOpen = ref(false);
const addErrors = ref<string[]>([]);
const addForm = reactive<{
  measurement_key: string;
  pid: PidForm;
  target: TargetForm;
}>({
  measurement_key: '',
  pid: defaultPidForm(),
  target: defaultTargetForm(),
});

const occupiedWorkerIds = computed(() => {
  const ids = new Set<string>();
  for (const worker of scope.feedbackEdit.workers) ids.add(worker.worker_id);
  for (const worker of liveWorkers.value) ids.add(worker.worker_id);
  return ids;
});
const nextWorkerId = computed(() => {
  let n = 0;
  while (occupiedWorkerIds.value.has(`w${n}`)) n += 1;
  return `w${n}`;
});

const addUnavailableReason = computed(() => {
  if (!feedbackKnown.value) return '正在等待实时反馈状态。';
  if (activeTags.value.length === 0) {
    return '当前没有生效测量，无法创建反馈任务。请先提交至少一项测量。';
  }
  if (!editReady.value) {
    return editData.value.loading
      ? '正在读取任务参数，读取完成后才能新增。'
      : '请先刷新任务参数，避免任务编号冲突。';
  }
  return '';
});
const canOpenAdd = computed(() => !busy.value && addUnavailableReason.value === '');
const addRealTarget = computed(() => addForm.target.chain !== 'none');

watch(activeTags, (tags) => {
  // 已起草的目标不能因为跨页删除测量而静默改订阅另一项。
  if (!tags.includes(addForm.measurement_key)) addForm.measurement_key = '';
});

function onOpenAdd(): void {
  if (!canOpenAdd.value) return;
  if (!addOpen.value) {
    const focus = scope.selectedMeasurementTag;
    addForm.measurement_key = focus && activeTags.value.includes(focus) ? focus : activeTags.value[0] ?? '';
    addErrors.value = [];
  }
  addSelected.value = true;
  addOpen.value = true;
}

function onCancelAdd(): void {
  addSelected.value = false;
  addOpen.value = false;
  addForm.pid = defaultPidForm();
  addForm.target = defaultTargetForm();
  addForm.measurement_key = activeTags.value[0] ?? '';
  addErrors.value = [];
}

async function onSubmitAdd(): Promise<void> {
  if (busy.value) return;
  if (addUnavailableReason.value) {
    addErrors.value = [addUnavailableReason.value];
    return;
  }
  const errors: string[] = [];
  if (!addForm.measurement_key || !activeTags.value.includes(addForm.measurement_key)) {
    errors.push('请选择一个当前 active 的测量 tag。');
  }
  const pidParsed = parsePidForm(addForm.pid);
  if (!pidParsed.ok) errors.push(...pidParsed.errors);
  const targetParsed = parseTargetForm(addForm.target);
  if (!targetParsed.ok) errors.push(...targetParsed.errors);
  if (errors.length > 0 || !pidParsed.ok || !targetParsed.ok) {
    addErrors.value = errors;
    return;
  }
  addErrors.value = [];
  const workerId = nextWorkerId.value;
  const result = await addFeedbackWorker({
    worker_id: workerId,
    measurement_key: addForm.measurement_key,
    pid_config: pidParsed.value,
    target: targetParsed.value,
  });
  if (result.phase === 'ok') {
    // 创建后立即定位到新任务，避免重复提交或沿用真实目标。
    selectWorker(workerId);
    revealSelection();
    onCancelAdd();
  }
}

/* ── 编辑表单 ─────────────────────────────────────────── */

interface EditState {
  workerId: string;
  baseRevision: number;
  pid: PidForm;
  target: TargetForm;
  baselinePid: PidConfigDto;
  baselineTarget: TargetDto | null;
  /** 上次提交部分成功/未确认后锁定旧表单，必须显式重新读取最新数据后才能再次提交。 */
  needsReload: boolean;
}

const edit = ref<EditState | null>(null);
const editErrors = ref<string[]>([]);

function buildEditState(worker: FeedbackEditWorkerDto): EditState {
  return {
    workerId: worker.worker_id,
    baseRevision: worker.pid_revision,
    pid: pidFormFromConfig(worker.pid_config),
    target: targetFormFromDto(worker.target),
    baselinePid: cloneJson(worker.pid_config),
    baselineTarget: cloneJson(worker.target),
    needsReload: false,
  };
}

function onEditWorker(card: WorkerCardView): void {
  if (busy.value || !editReady.value) return;
  const worker = feedbackEditWorker(card.workerId);
  if (!worker) return;
  edit.value = buildEditState(worker);
  editErrors.value = [];
}

function onCancelEdit(): void {
  edit.value = null;
  editErrors.value = [];
}

const editPidChanged = computed(() => {
  if (!edit.value) return false;
  return pidFormDiffers(edit.value.pid, edit.value.baselinePid);
});
const editTargetParsed = computed<ParseResult<TargetDto | null> | null>(() => {
  if (!edit.value) return null;
  return parseTargetForm(edit.value.target);
});
const editTargetChanged = computed(() => {
  if (!edit.value || !editTargetParsed.value) return false;
  if (!editTargetParsed.value.ok) return true;
  return JSON.stringify(editTargetParsed.value.value) !== JSON.stringify(edit.value.baselineTarget);
});
const editDirtyLabel = computed(() => {
  if (!edit.value) return '';
  if (edit.value.needsReload) return '需先重新读取最新编辑数据';
  const pid = editPidChanged.value;
  const target = editTargetChanged.value;
  if (!pid && !target) return '未检测到修改';
  if (pid && target) return '有修改：PID 参数 + 目标链路';
  if (pid) return '有修改：仅 PID 参数';
  return '有修改：仅目标链路';
});
const editRealTarget = computed(() => Boolean(edit.value && edit.value.target.chain !== 'none'));

/** 判断测量 tag 当前是否为 Ratio（生效规格优先，其次配置草稿；仅用于非阻断提示）。 */
function isRatioMeasurement(key: string): boolean {
  if (!key) return false;
  const spec = activeSpecs.value.find((item) => item.tag === key);
  if (spec) return isRatioFeature(spec.feature);
  const row = scope.measurementDraft.find((item) => item.spec.tag.trim() === key);
  return row ? isRatioFeature(row.spec.feature) : false;
}

// 旧 Qt 行为提示（非阻断）：Ratio 反馈只在 DAC（B 通道电压）链路使用；无目标/非 DAC 标量不提示。
const addRatioChainWarning = computed(
  () =>
    isRatioMeasurement(addForm.measurement_key) &&
    (addForm.target.chain === 'ad9910' || addForm.target.chain === 'rtmq'),
);
const editMeasurementKey = computed(() =>
  edit.value ? feedbackEditWorker(edit.value.workerId)?.measurement_key ?? '' : '',
);
const editRatioChainWarning = computed(
  () =>
    Boolean(edit.value) &&
    isRatioMeasurement(editMeasurementKey.value) &&
    (edit.value?.target.chain === 'ad9910' || edit.value?.target.chain === 'rtmq'),
);

async function onReloadEditBaseline(): Promise<void> {
  const state = edit.value;
  if (!state || busy.value) return;
  const ok = await refreshFeedbackList();
  if (state !== edit.value) return;
  const worker = feedbackEditWorker(state.workerId);
  if (ok && worker) {
    edit.value = buildEditState(worker);
    editErrors.value = [];
  } else {
    editErrors.value = [
      state.needsReload
        ? '重新读取反馈编辑数据失败（或任务已不存在）；当前表单保持锁定且未被覆盖，仍禁止直接再次提交；请稍后重试“重新读取最新编辑数据”。'
        : '重新读取反馈编辑数据失败（或任务已不存在）；未更改当前表单，运行时配置未被覆盖。',
    ];
  }
}

function validateEditForm(state: EditState): { pid: PidConfigDto | null; target: TargetDto | null; errors: string[] } {
  const errors: string[] = [];
  const pidParsed = parsePidForm(state.pid);
  if (!pidParsed.ok) errors.push(...pidParsed.errors);
  const targetParsed = parseTargetForm(state.target);
  if (!targetParsed.ok) errors.push(...targetParsed.errors);
  return {
    pid: pidParsed.ok ? pidParsed.value : null,
    target: targetParsed.ok ? targetParsed.value : null,
    errors,
  };
}

function blockEditWhenReloadRequired(state: EditState): boolean {
  if (!state.needsReload) return false;
  editErrors.value = [
    `任务 ${state.workerId} 上次提交存在部分成功或未确认结果；当前表单的版本基准禁止直接再次提交。请先点击“重新读取最新编辑数据”核对 PID、目标与 pid_revision 后再修改。`,
  ];
  return true;
}

async function executeEditSubmit(): Promise<void> {
  const state = edit.value;
  if (!state || busy.value) return;
  if (blockEditWhenReloadRequired(state)) return;
  const validated = validateEditForm(state);
  if (validated.errors.length > 0 || validated.pid === null) {
    editErrors.value = validated.errors.length ? validated.errors : ['PID 参数校验未通过。'];
    return;
  }
  const pidChanged = pidFormDiffers(state.pid, state.baselinePid);
  const targetChanged = JSON.stringify(validated.target) !== JSON.stringify(state.baselineTarget);
  if (!pidChanged && !targetChanged) {
    editErrors.value = ['未检测到 PID 或目标链路修改，未发送写请求。'];
    return;
  }
  editErrors.value = [];
  const result = await applyFeedbackEdit({
    workerId: state.workerId,
    baseRevision: state.baseRevision,
    pidChanged,
    pidConfig: validated.pid,
    targetChanged,
    target: validated.target,
  });
  if (result.phase === 'ok') {
    const refreshed = feedbackEditWorker(state.workerId);
    if (refreshed) {
      // 成功后以服务端刷新后的最新 PID/target/revision 重建表单基线。
      edit.value = buildEditState(refreshed);
    } else {
      edit.value = null;
    }
    editErrors.value = [];
    return;
  }
  // 失败/未知：保留用户输入，但绝不把刷新后的 revision/PID 自动并入旧表单基线
  //（避免把其他修改或同名重建后的版本当作本次编辑结果）。部分成功/未确认时锁定
  // 当前表单，必须显式“重新读取最新编辑数据”后才能再次提交。
  const anyCommitted = result.pidUpdated || result.targetUpdated;
  if (anyCommitted) {
    edit.value = { ...state, needsReload: true };
  }
  const partialNote = result.pidUpdated && !result.targetUpdated
    ? 'PID 更新已获服务端确认，但目标链路未提交或结果未确认；当前表单的版本基准已过期，禁止直接再次提交。请先点击“重新读取最新编辑数据”核对当前 PID、目标与 pid_revision 后再修改。'
    : anyCommitted
      ? '写操作已部分或全部获服务端确认，但整体回执未确认；禁止直接再次提交当前表单。请先点击“重新读取最新编辑数据”核对当前状态后再修改。'
      : null;
  editErrors.value = [
    result.message,
    ...(partialNote ? [partialNote] : []),
    ...(result.phase === 'unknown'
      ? ['结果未知：已重读 state 与 GET /api/feedback；未自动重试。若冲突/版本过期，请先“重新读取最新编辑数据”再修改。']
      : anyCommitted
        ? []
        : ['运行时配置保持原状；如为版本冲突，请先“重新读取最新编辑数据”再修改。']),
  ];
}

async function onSubmitEdit(): Promise<void> {
  const state = edit.value;
  if (!state || busy.value) return;
  if (blockEditWhenReloadRequired(state)) return;
  const validated = validateEditForm(state);
  if (validated.errors.length > 0 || validated.pid === null) {
    editErrors.value = validated.errors.length ? validated.errors : ['PID 参数校验未通过。'];
    return;
  }
  const pidChanged = pidFormDiffers(state.pid, state.baselinePid);
  const targetChanged = JSON.stringify(validated.target) !== JSON.stringify(state.baselineTarget);
  if (!pidChanged && !targetChanged) {
    editErrors.value = ['未检测到 PID 或目标链路修改，未发送写请求。'];
    return;
  }
  editErrors.value = [];
  if (targetChanged) {
    confirmState.value = {
      kind: 'edit',
      workerId: state.workerId,
      title: '确认变更目标链路',
      message:
        `将更新任务 ${state.workerId} 的目标链路：${targetTextFromDto(validated.target)}。` +
        `${pidChanged ? '先提交 PID 修改（expected=打开时 pid_revision），成功且刷新版本精确 +1 后再提交目标修改；若刷新版本包含其他修改或同名重建则目标不提交并锁定表单要求重新读取；PID 失败则不提交目标。' : '仅提交目标修改（expected=当前已读取的 pid_revision）。'}` +
        '目标变更成功后，核心会把任务暂停并要求人工恢复，不会自动恢复输出；旧版本/冲突会被拒绝且不覆盖运行时配置。',
      confirmLabel: '确认保存修改',
    };
    return;
  }
  await executeEditSubmit();
}

/* ── 暂停 / 恢复 / 移除 / 确认 ─────────────────────────── */

interface ConfirmState {
  kind: 'remove' | 'resume' | 'edit';
  revision?: number;
  workerId: string;
  title: string;
  message: string;
  confirmLabel: string;
}

const confirmState = ref<ConfirmState | null>(null);

function cancelConfirm(): void {
  confirmState.value = null;
}

function askRemove(card: WorkerCardView): void {
  if (busy.value) return;
  confirmState.value = {
    kind: 'remove',
    workerId: card.workerId,
    title: '确认移除反馈任务',
    message: `将移除任务 ${card.workerId}（测量 ${card.measurementKey}；链路 ${card.targetText}）。移除后该任务不再运行、不再出现在反馈列表；不会自动恢复或重放旧命令。`,
    confirmLabel: '确认移除',
  };
}

function askResume(card: WorkerCardView): void {
  if (busy.value) return;
  if (card.targetIsReal) {
    confirmState.value = {
      kind: 'resume',
      revision: card.pidRevision,
      workerId: card.workerId,
      title: '确认人工放行 / 恢复输出',
      message:
        `将向任务 ${card.workerId} 发送 resume（人工放行意图）。目标链路：${card.targetText}。` +
        '即使 resume 回执成功，页面也不会把任务标记为 running/已许可；核心仍校验设备健康、帧时效、测量定义与人工许可，不满足时保持暂停并显示原因。请先核对现场输出安全。',
      confirmLabel: '人工放行 / 恢复输出',
    };
  } else {
    confirmState.value = {
      kind: 'resume',
      revision: card.pidRevision,
      workerId: card.workerId,
      title: '确认恢复反馈任务',
      message: `将向任务 ${card.workerId} 发送 resume（无真实输出目标，仅测试）。是否运行/已许可以后续 state.feedback 为准。`,
      confirmLabel: '确认恢复',
    };
  }
}

async function onPause(card: WorkerCardView): Promise<void> {
  if (busy.value) return;
  await pauseFeedbackWorker(card.workerId);
}

async function onConfirmOk(): Promise<void> {
  const state = confirmState.value;
  if (!state || busy.value) return;
  confirmState.value = null;
  if (state.kind === 'remove') {
    const result = await removeFeedbackWorker(state.workerId);
    if (result.phase === 'ok' && edit.value?.workerId === state.workerId) {
      edit.value = null;
      editErrors.value = [];
    }
    return;
  }
  if (state.kind === 'resume') {
    await resumeFeedbackWorker(state.workerId);
    return;
  }
  await executeEditSubmit();
}

function onRefresh(): void {
  if (editData.value.loading) return;
  void refreshFeedbackList();
}

// 暂时未知时保留草稿，撤下旧确认。只有服务明确移除任务才丢弃对应草稿。
watch(feedbackRevisionSignature, () => {
  const pending = confirmState.value;
  if (pending) {
    const worker = liveWorkers.value.find(w => w.worker_id === pending.workerId);
    if (!worker || (pending.kind === 'resume' && worker.pid_revision !== pending.revision)) cancelConfirm();
  }
  if (feedbackKnown.value && edit.value && !liveWorkers.value.some(w => w.worker_id === edit.value?.workerId)) {
    onCancelEdit();
  }
});

const partialEditTargetText = computed(() => {
  const target = command.value.editProgress?.target;
  if (target === 'rejected') return '被拒绝';
  if (target === 'unknown') return '结果未知（未确认是否生效）';
  if (target === 'not_submitted') return '未提交';
  return '状态待核对';
});

const partialEditReceipt = computed(() => {
  const progress = command.value.editProgress;
  if (
    !progress ||
    progress.pid !== 'confirmed' ||
    (command.value.phase !== 'failed' && command.value.phase !== 'unknown')
  ) {
    return null;
  }
  return {
    label: `部分已提交 / 目标${partialEditTargetText.value}`,
    note:
      command.value.phase === 'unknown'
        ? `PID 已提交，但目标链路${partialEditTargetText.value}；当前属于部分提交，未自动重试写请求。已重读 state 与 GET /api/feedback，请核对实时状态/编辑数据并重新读取最新编辑数据后再操作。`
        : `PID 已提交，但目标链路${partialEditTargetText.value}；当前属于部分提交，未自动重试。请根据 error_code / message 核对原因，并重新读取最新编辑数据后再操作。`,
  };
});

const phaseLabel = computed(() => {
  if (partialEditReceipt.value) return partialEditReceipt.value.label;
  switch (command.value.phase) {
    case 'pending':
      return '等待回执';
    case 'ok':
      return '操作完成';
    case 'failed':
      return '未生效 / 被拒绝';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

const query = ref('');
const addSelected = ref(false);
const creating = computed(() => feedbackKnown.value && addSelected.value);
const indexPane = ref<HTMLElement>();
const detailPane = ref<HTMLElement>();
const card = computed(() => cards.value.find(c => c.workerId === desk.workerId) ?? cards.value[0]);
const filtered = computed(() => {
  const keyword = query.value.trim().toLowerCase();
  return keyword ? cards.value.filter(c =>
    [c.workerId, c.measurementKey, displayName(c.measurementKey), c.targetText].some(
      text => text.toLowerCase().includes(keyword),
    ),
  ) : cards.value;
});
const editing = computed(() => !creating.value && edit.value && edit.value.workerId === card.value?.workerId ? edit.value : null);
const form = computed(() => creating.value ? addForm : editing.value);
const prefix = computed(() => creating.value ? 'feedback-add-' : 'feedback-edit-');
const errors = computed(() => creating.value ? addErrors.value : editErrors.value);
const selectedTag = computed(() => creating.value ? addForm.measurement_key : card.value?.measurementKey ?? '');
const spec = computed(() => specsByTag.value.get(selectedTag.value));
const unit = computed(() => !spec.value || isRatioFeature(spec.value.feature) ? '' : 'V');
const minute = computed(() => {
  if (desk.tool !== 'feedback' || !spec.value || editing.value) return [];
  const goal = creating.value ? null : card.value?.live.preset_value ?? null;
  return asPoints(trendFor(selectedTag.value)?.points ?? [], scope.nowPerf - MINUTE, goal);
});

function selectWorker(id: string): void {
  addSelected.value = false;
  desk.workerId = id;
  if (detailPane.value) detailPane.value.scrollTop = 0;
}

function alignIndex(): void {
  if (desk.tool !== 'feedback' || !indexPane.value) return;
  const row = indexPane.value.querySelector('.is-linked')?.getBoundingClientRect();
  if (!row) return;
  const list = indexPane.value.getBoundingClientRect();
  if (row.top < list.top) indexPane.value.scrollTop -= list.top - row.top;
  else if (row.bottom > list.bottom) indexPane.value.scrollTop += row.bottom - list.bottom;
}

let resize: ResizeObserver | undefined;
onMounted(() => {
  if (!indexPane.value) return;
  resize = new ResizeObserver(alignIndex);
  resize.observe(indexPane.value);
});
onBeforeUnmount(() => resize?.disconnect());

function revealSelection(): void {
  query.value = '';
  void nextTick(alignIndex);
}

// 跳往诊断再回来时只恢复对应任务，未完成的草稿始终保留原任务标识。
watch(() => desk.tool, tool => {
  if (tool === 'feedback') {
    addSelected.value = addOpen.value && !card.value;
    revealSelection();
  } else cancelConfirm();
});
watch([() => card.value?.workerId, () => !query.value], () => {
  if (desk.tool === 'feedback' && !query.value) revealSelection();
});
watch(creating, () => {
  if (detailPane.value) detailPane.value.scrollTop = 0;
});

const restored = computed(() => {
  const restore = scope.state?.restore;
  if (!restore?.known || restore.phase === 'idle') return '';
  const source = restore.source === 'startup' ? '启动恢复' : '配置恢复';
  if (restore.phase === 'applied') return source + '后，带真实目标的任务初始暂停，需人工放行。';
  if (restore.phase === 'cancelled') return source + '已取消，旧反馈批次未投递。';
  if (restore.phase === 'failed') return source + '失败，未自动重试。';
  return source + '进行中，手动反馈操作会取消尚未投递的旧批次。';
});

const confirmDialog = ref<HTMLDialogElement>();
watch(confirmState, state => {
  if (state) confirmDialog.value?.showModal();
  else confirmDialog.value?.close();
}, { flush: 'post' });
</script>

<template>
  <section class="task-manager tools-grid" data-testid="feedback-panel" aria-label="反馈任务管理">
    <aside class="surface tool-pane tasks">
      <header class="instrument-bar grain">
        <h2>反馈任务</h2>
        <span class="quiet" data-testid="feedback-state-summary" :data-known="feedbackKnown"
          :data-running-count="scope.state?.feedback.running_count ?? ''" :data-total-count="scope.state?.feedback.total_count ?? ''">
          {{ feedbackKnown ? '运行 ' + scope.state?.feedback.running_count + ' / ' + scope.state?.feedback.total_count : '状态未知' }}
        </span>
        <span class="grow"></span>
        <button class="key" data-testid="feedback-add-open" :disabled="!canOpenAdd || creating"
          :title="addUnavailableReason" @click="onOpenAdd">{{ creating ? '正在新增' : addOpen ? '继续新增' : '＋ 新增任务' }}</button>
      </header>
      <div class="task-search">
        <input v-model="query" type="search" class="input" placeholder="查找任务、测量或目标 IP" aria-label="查找反馈任务" data-testid="worker-search" />
        <span class="mono">{{ feedbackKnown ? filtered.length : '—' }}</span>
      </div>
      <button v-if="feedbackKnown && edit && !editing" class="draft-jump" @click="selectWorker(edit.workerId); revealSelection()">
        返回 {{ edit.workerId }} 的编辑草稿 ↗
      </button>
      <div class="task-index-head">
        <span>任务</span><span>订阅测量</span><span>目标值</span><span>状态</span>
      </div>
      <div ref="indexPane" class="scroll-pane task-index" data-testid="feedback-workers">
        <button v-for="item in filtered" :key="item.workerId" class="feedback-card"
          :class="{ 'is-linked': !creating && card?.workerId === item.workerId }"
          :aria-pressed="!creating && card?.workerId === item.workerId"
          :data-testid="'feedback-worker-' + item.workerId" :data-worker-id="item.workerId"
          :data-status="item.status" :data-pid-revision="item.pidRevision ?? ''"
          :data-measurement-key="item.measurementKey" :data-target-real="item.targetIsReal"
          :title="[item.workerId, displayName(item.measurementKey), item.measurementKey, item.targetText, item.stopReason, item.senderError].filter(Boolean).join(' · ')"
          @click="selectWorker(item.workerId)">
          <b class="mono">{{ item.workerId }}</b>
          <span :data-testid="'feedback-worker-measurement-' + item.workerId">{{ displayName(item.measurementKey) }}</span>
          <span class="mono">{{ formatNumber(item.live.preset_value, 5) }}</span>
          <span class="task-state" :class="'state-' + statusTone(item.status)" :data-testid="'feedback-worker-status-' + item.workerId"
            :data-status="item.status">{{ statusText(item.status) }}</span>
        </button>
        <p v-if="cards.length && !filtered.length" class="empty-note">没有匹配的任务 <button class="inline-key" @click="query = ''">清空搜索</button></p>
        <p v-if="!feedbackKnown" class="empty-note" data-testid="feedback-unknown">实时状态未知，等待服务端更新。</p>
        <p v-if="feedbackKnown && !cards.length" class="empty-note" data-testid="feedback-empty">尚无反馈任务</p>
      </div>
      <footer class="pane-foot">
        <span data-testid="feedback-edit-state" :data-loaded="editReady" :data-loading="editData.loading" :data-error="!!editData.error">
          {{ editData.loading ? '正在读取参数…' : editReady ? editData.workers.length + ' 个任务 · ' + formatClock(editData.fetchedAt) : '参数未就绪' }}
        </span>
        <span class="grow"></span>
        <button class="inline-key" data-testid="feedback-refresh" :disabled="editData.loading || busy" @click="onRefresh">刷新参数</button>
      </footer>
    </aside>

    <div class="surface tool-pane task-work">
      <header class="instrument-bar grain">
        <template v-if="creating">
          <h2>新建反馈任务</h2><span class="quiet">订阅已生效的测量</span>
        </template>
        <template v-else-if="card">
          <h2 class="mono" :title="card.workerId">{{ card.workerId }}</h2>
          <strong :class="'state-' + statusTone(card.status)">{{ statusText(card.status) }}</strong>
          <span class="quiet mono" :data-testid="'feedback-worker-revision-' + card.workerId">PID v{{ card.pidRevision ?? '—' }}</span>
          <span class="grow"></span>
          <button class="key" :data-testid="'feedback-pause-' + card.workerId"
            :disabled="busy || card.status === 'paused'" @click="onPause(card)">暂停</button>
          <button class="key" :data-testid="'feedback-resume-' + card.workerId"
            :disabled="busy || card.status === 'running'" @click="askResume(card)">
            {{ card.targetIsReal ? '人工放行 / 恢复输出' : '恢复' }}
          </button>
          <button v-if="!editing" class="key locate-key" :data-testid="'feedback-edit-' + card.workerId"
            :disabled="busy || !editReady || !card.edit || !!edit"
            :title="edit ? '请先完成或取消 ' + edit.workerId + ' 的编辑' : '修改 PID 和目标链路'" @click="onEditWorker(card)">编辑参数</button>
          <button class="inline-key danger-link" :data-testid="'feedback-remove-' + card.workerId" :disabled="busy" @click="askRemove(card)">移除</button>
        </template>
        <h2 v-else>任务详情</h2>
      </header>

      <div ref="detailPane" class="scroll-pane task-detail">
        <p v-if="editData.loading && !editData.loadedOnce" data-testid="feedback-loading" class="empty-note">正在读取任务参数…</p>
        <div v-if="editData.error" class="error-box" data-testid="feedback-load-error" role="alert">
          {{ editData.error }}
          <button class="key" data-testid="feedback-retry-load" :disabled="editData.loading" @click="onRefresh">重试读取</button>
        </div>
        <div v-if="feedbackKnown && !activeTags.length" class="warn-box" data-testid="feedback-add-unavailable">
          {{ addUnavailableReason }} <button class="inline-key" @click="openTool('measurements')">打开测量编辑 ↗</button>
        </div>
        <template v-if="card && !creating">
          <div class="subscription-line">
            <span class="quiet">订阅</span>
            <b :title="displayName(selectedTag)">{{ displayName(selectedTag) }}</b>
            <span v-if="selectedTag !== displayName(selectedTag)" class="mono quiet">{{ selectedTag }}</span>
            <span class="mono quiet">{{ sourceText(spec) }}</span>
            <span class="grow"></span>
            <button class="inline-key" @click="goToWorker(card.workerId)">长期趋势 ↗</button>
            <button class="inline-key" data-testid="worker-measurement" :disabled="!spec"
              @click="selectActive(selectedTag); openTool('measurements')">测量编辑 ↗</button>
            <button class="inline-key" data-testid="worker-diagnose" :disabled="!spec" @click="showPage('scope', true, selectedTag)">示波定位 ↗</button>
          </div>
          <div class="stat-strip" :data-testid="'feedback-worker-values-' + card.workerId">
            <div><span>目标值 {{ unit }}</span><b>{{ formatNumber(card.live.preset_value, 6) }}</b></div>
            <div class="readout"><span>实测值 {{ unit }}</span><b>{{ formatNumber(card.live.last_value, 6) }}</b></div>
            <div><span>误差 {{ unit }}</span><b>{{ formatNumber(card.live.last_error, 6) }}</b></div>
            <div><span>误差 σ {{ unit }}</span><b>{{ formatNumber(card.live.errors_std, 6) }}</b></div>
            <div><span>误差计数</span><b>{{ card.live.errors_count ?? '—' }}</b></div>
          </div>
          <div v-if="card.stopReason || card.senderError || pauseReasonText(card)" class="task-reason"
            :class="{ 'is-fault': card.senderError }" :data-testid="'feedback-worker-reason-' + card.workerId">
            <strong v-if="card.stopReason" :data-testid="'feedback-worker-stop-reason-' + card.workerId">{{ card.stopReason }}</strong>
            <strong v-if="card.senderError" :data-testid="'feedback-worker-sender-error-' + card.workerId">发送失败 · {{ card.senderError }}</strong>
            <span :data-testid="'feedback-worker-pause-reason-' + card.workerId">{{ pauseReasonText(card) }}</span>
          </div>
          <div v-if="desk.tool === 'feedback' && !editing" class="minute-trace">
            <div class="section-line">
              <h3>订阅测量 · 近 60 秒</h3><span class="quiet">虚线为当前目标值</span>
              <span class="grow"></span>
              <span class="mono quiet" :data-testid="'feedback-worker-frames-' + card.workerId">
                已处理 {{ card.live.frames_processed ?? '—' }} · 跳过 {{ card.live.frames_skipped ?? '—' }} · 合并 {{ card.live.frames_coalesced ?? '—' }}
              </span>
            </div>
            <HistoryChart style-type="short" :label="selectedTag + ' 近一分钟测量'" :points="minute"
              :start="scope.nowPerf - MINUTE" :end="scope.nowPerf" :gap="3000" />
          </div>
          <div class="target-line" :data-testid="'feedback-worker-chain-' + card.workerId" :data-real="card.targetIsReal">
            <b>{{ card.targetIsReal ? '真实目标' : '无真实目标' }}</b>
            <span class="mono" :data-testid="'feedback-worker-target-' + card.workerId">{{ card.targetIsReal ? card.targetText : '仅测试，不产生真实输出' }}</span>
          </div>
        </template>
        <div v-else-if="!creating" class="tool-blank">
          <h3>{{ feedbackKnown ? '还没有反馈任务' : '正在等待任务状态' }}</h3>
          <template v-if="feedbackKnown">
            <p>从生效测量新建任务，或从配置草稿恢复已有任务。</p>
            <button class="key" @click="openTool('config')">查看配置</button>
          </template>
          <p v-else>本页保留未提交的草稿。待实时状态恢复后再操作。</p>
        </div>

        <div v-if="creating || card" :data-testid="form ? prefix + 'form' : undefined" :data-worker-id="editing?.workerId">
          <div v-if="creating" class="worker-source">
            <label class="field">任务编号<input class="input mono" readonly :value="nextWorkerId" data-testid="feedback-add-worker-id" /></label>
            <label class="field">订阅测量
              <select v-model="addForm.measurement_key" class="input" data-testid="feedback-add-measurement" :disabled="busy || !activeTags.length">
                <option v-if="!addForm.measurement_key" disabled value="">原订阅已移除，请重新选择</option>
                <option v-for="tag in activeTags" :key="tag" :value="tag">{{ displayName(tag) }}{{ tag === displayName(tag) ? '' : ' · ' + tag }}</option>
              </select>
            </label>
            <span class="mono quiet">{{ sourceText(spec) }}</span>
          </div>
          <div class="section-line">
            <h3>{{ form ? 'PID 参数草稿' : 'PID 参数' }}</h3>
            <span v-if="editing" class="quiet" data-testid="feedback-edit-base-revision" :data-base-revision="editing.baseRevision">
              编辑基准 v{{ editing.baseRevision }} · 输入框上方为当前值
            </span>
            <span v-else-if="card && !creating" class="quiet">{{ card.edit ? '已读取的参数' : '实时值' }}</span>
            <span class="grow"></span>
            <span v-if="editing" :class="editPidChanged || editTargetChanged ? 'warning' : 'quiet'" data-testid="feedback-edit-dirty">{{ editDirtyLabel }}</span>
          </div>
          <div class="pid-fields" :class="{ 'is-writing': form }" :data-testid="!creating && card ? 'feedback-worker-pid-' + card.workerId : undefined">
            <div v-for="meta in PID_FIELD_META" :key="meta.key" class="field" :title="meta.hint"
              :class="{ changed: editing && Number(editing.pid[meta.key]) !== card?.pid?.[meta.key] }">
              <label :for="form ? prefix + meta.testid : undefined">
                {{ meta.label }} {{ meta.key === 'preset_value' ? unit : meta.unit }}
                <b v-if="!creating" class="mono">{{ formatNumber(card?.pid?.[meta.key], 7) }}</b>
              </label>
              <input v-if="form" :id="prefix + meta.testid" v-model="form.pid[meta.key]" class="input mono"
                type="text" inputmode="decimal" :step="meta.step" :data-testid="prefix + meta.testid" autocomplete="off" :disabled="busy" />
            </div>
          </div>

          <fieldset v-if="form" class="target-editor" :disabled="busy">
            <legend>输出链路</legend>
            <div class="field">
              <label :for="prefix + 'target-type'">目标类型</label>
              <select :id="prefix + 'target-type'" v-model="form.target.chain" class="input" :data-testid="prefix + 'target-type'">
                <option value="none">无目标 · 仅测试</option>
                <option value="ad9910">AD9910 · DDS</option>
                <option value="rtmq">RTMQ</option>
                <option value="dac">DAC · B 通道</option>
              </select>
            </div>
            <div v-if="form.target.chain === 'ad9910'" class="target-fields" :data-testid="prefix + 'ad9910-fields'">
              <div class="form-grid">
                <div class="field">
                  <label :for="prefix + 'ad9910-ip'">IP</label>
                  <input :id="prefix + 'ad9910-ip'" v-model="form.target.ad9910.ip" class="input mono" type="text" :data-testid="prefix + 'ad9910-ip'" placeholder="192.168.1.100" autocomplete="off" />
                </div>
                <div class="field">
                  <label :for="prefix + 'ad9910-port'">端口</label>
                  <input :id="prefix + 'ad9910-port'" v-model="form.target.ad9910.port" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'ad9910-port'" placeholder="3251" />
                </div>
                <div class="field">
                  <label :for="prefix + 'ad9910-device-id'">Device ID <span class="unit">hex</span></label>
                  <input :id="prefix + 'ad9910-device-id'" v-model="form.target.ad9910.device_id" class="input mono" type="text" :data-testid="prefix + 'ad9910-device-id'" placeholder="0x0D11" autocomplete="off" spellcheck="false" />
                </div>
                <div class="field">
                  <label :for="prefix + 'ad9910-profile'">Profile</label>
                  <input :id="prefix + 'ad9910-profile'" v-model="form.target.ad9910.profile" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'ad9910-profile'" placeholder="0" />
                </div>
              </div>
            </div>
            <div v-else-if="form.target.chain === 'rtmq'" class="target-fields" :data-testid="prefix + 'rtmq-fields'">
              <div class="form-grid">
                <div class="field">
                  <label :for="prefix + 'rtmq-ip'">IP</label>
                  <input :id="prefix + 'rtmq-ip'" v-model="form.target.rtmq.ip" class="input mono" type="text" :data-testid="prefix + 'rtmq-ip'" placeholder="192.168.1.100" autocomplete="off" />
                </div>
                <div class="field">
                  <label :for="prefix + 'rtmq-port'">端口</label>
                  <input :id="prefix + 'rtmq-port'" v-model="form.target.rtmq.port" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'rtmq-port'" placeholder="18861" />
                </div>
                <div class="field">
                  <label :for="prefix + 'rtmq-card'">板卡号</label>
                  <input :id="prefix + 'rtmq-card'" v-model="form.target.rtmq.card_index" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'rtmq-card'" placeholder="0" />
                </div>
                <div class="field">
                  <label :for="prefix + 'rtmq-sbg'">边带通道</label>
                  <input :id="prefix + 'rtmq-sbg'" v-model="form.target.rtmq.sbg_channel" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'rtmq-sbg'" placeholder="0" />
                </div>
              </div>
            </div>
            <div v-else-if="form.target.chain === 'dac'" class="target-fields" :data-testid="prefix + 'dac-fields'">
              <div class="form-grid">
                <div class="field">
                  <label :for="prefix + 'dac-ip'">IP</label>
                  <input :id="prefix + 'dac-ip'" v-model="form.target.dac.ip" class="input mono" type="text" :data-testid="prefix + 'dac-ip'" placeholder="192.168.1.58" autocomplete="off" />
                </div>
                <div class="field">
                  <label :for="prefix + 'dac-port'">端口</label>
                  <input :id="prefix + 'dac-port'" v-model="form.target.dac.port" class="input mono" type="text" inputmode="decimal" :data-testid="prefix + 'dac-port'" placeholder="18863" />
                </div>
                <div class="field">
                  <label :for="prefix + 'dac-scale'">比例 · V / ΔPID</label>
                  <input :id="prefix + 'dac-scale'" v-model="form.target.dac.scale" class="input mono" type="text" inputmode="decimal" step="0.1" :data-testid="prefix + 'dac-scale'" placeholder="1.0" />
                </div>
              </div>
            </div>
          </fieldset>
          <template v-if="form">
            <div v-if="creating ? addRealTarget : editRealTarget" class="warn-box" :data-testid="prefix + 'risk'">
              <template v-if="creating"><strong>可能直接输出。</strong>健康 ART 上新建真实目标时，许可成立即可运行。请核对 {{ chainLabel(form.target.chain) }} 地址和现场安全。模拟、设备异常或测量失效时保持暂停。</template>
              <template v-else>变更真实目标后任务会暂停，需人工放行。只改 PID 不会改变输出许可。</template>
            </div>
            <p v-else class="tool-tip" :data-testid="prefix + 'none-note'">
              {{ creating ? '无目标任务仅用于测试，不产生真实输出。' : '选择无目标并提交链路变更将移除目标（target=null），任务会暂停并等待人工恢复。' }}
            </p>
            <p v-if="creating ? addRatioChainWarning : editRatioChainWarning" class="warn-box"
              :data-testid="creating ? 'feedback-ratio-chain-warning' : 'feedback-edit-ratio-chain-warning'">
              比值反馈通常使用 DAC 的 B 通道电压，当前链路可能无法收敛。
            </p>
          </template>
        </div>
        <div v-if="creating && desk.tool === 'feedback' && spec" class="minute-trace new-source-preview">
          <div class="section-line">
            <h3>订阅预览 · {{ selectedTag }}</h3>
            <span class="quiet">近 60 秒的测量读数</span>
            <span class="grow"></span>
            <button class="inline-key" @click="showPage('scope', true, selectedTag)">示波定位 ↗</button>
          </div>
          <HistoryChart style-type="short" :label="selectedTag + ' 近一分钟测量'" :points="minute"
            :start="scope.nowPerf - MINUTE" :end="scope.nowPerf" :gap="3000" />
        </div>
        <p v-if="feedbackKnown && restored && !creating && (card?.targetIsReal || scope.state?.restore.phase !== 'applied')"
          class="tool-tip" data-testid="feedback-restore-note">{{ restored }}</p>
      </div>
      <div v-if="errors.length && form" class="error-box task-errors" :data-testid="prefix + 'validation'" role="alert">
        <p v-for="(error, i) of errors" :key="i">{{ error }}</p>
      </div>
      <footer v-if="form" class="pane-foot">
        <template v-if="creating">
          <span>仅新建当前任务，配置文件保持不变</span>
          <span class="grow"></span>
          <button class="key" data-testid="feedback-add-cancel" :disabled="busy" @click="onCancelAdd">取消</button>
          <button class="key locate-key" data-testid="feedback-submit-add" :disabled="!canOpenAdd || !addForm.measurement_key" @click="onSubmitAdd">创建 {{ nextWorkerId }}</button>
        </template>
        <template v-else-if="editing">
          <button class="inline-key" data-testid="feedback-edit-reload" title="用最新参数替换本次编辑草稿"
            :disabled="busy || editData.loading" @click="onReloadEditBaseline">重新读取最新编辑数据</button>
          <span class="grow"></span>
          <button class="key" data-testid="feedback-edit-cancel" :disabled="busy" @click="onCancelEdit">关闭编辑</button>
          <button class="key locate-key" data-testid="feedback-submit-edit" :disabled="busy || editing.needsReload"
            @click="onSubmitEdit">提交 {{ editing.workerId }} 修改</button>
        </template>
      </footer>
      <div
        v-show="command.phase !== 'idle'" class="result-box task-receipt"
        :class="`result-${command.phase}`"
        data-testid="feedback-command-result"
        :data-phase="command.phase"
        :data-action="command.action"
        :data-worker-id="command.workerId"
        :data-error-code="command.errorCode || ''"
        :data-http-status="command.httpStatus ?? ''"
        role="status"
        aria-live="polite"
      >
        <div class="result-head">
          <span class="result-badge">{{ phaseLabel }}</span>
          <span class="result-meta mono">
            <template v-if="command.action">action {{ command.action }}</template>
            <template v-if="command.workerId"> · worker {{ command.workerId }}</template>
            <template v-if="command.requestId"> · 请求 #{{ command.requestId }}</template>
            <template v-if="command.changeId !== null"> · change #{{ command.changeId }}</template>
            <template v-if="command.errorCode"> · {{ command.errorCode }}</template>
            <template v-if="command.httpStatus !== null"> · HTTP {{ command.httpStatus }}</template>
          </span>
          <button class="inline-key receipt-dismiss" data-testid="feedback-command-dismiss"
            :disabled="command.phase === 'pending'" title="关闭回执提示（不影响实时状态与输出许可）"
            @click="onDismissReceipt">关闭</button>
        </div>
        <p class="result-message" data-testid="feedback-command-message">{{ command.message }}</p>
        <p v-if="command.phase === 'pending'" class="result-note">等待回执，请勿重复提交。</p>
        <p v-else-if="command.phase === 'ok' && command.action === 'resume'" class="result-note">回执不代表任务已运行，输出许可仍由服务端决定。</p>
        <p v-else-if="command.phase === 'unknown'" class="result-note">{{ partialEditReceipt?.note ?? '结果未知，已重读状态，未自动重试。请核对当前参数。' }}</p>
        <p v-else-if="command.phase === 'failed'" class="result-note">{{ partialEditReceipt?.note ?? '未自动重试。版本冲突时，请重新读取最新编辑数据。' }}</p>
      </div>
    </div>

    <dialog v-if="confirmState" ref="confirmDialog" class="confirm-dialog" data-testid="feedback-confirm-dialog"
      :data-kind="confirmState.kind" :data-worker-id="confirmState.workerId" role="alertdialog"
      aria-labelledby="feedback-confirm-title" aria-describedby="feedback-confirm-message" @cancel.prevent="cancelConfirm">
      <h3 id="feedback-confirm-title" class="confirm-title" data-testid="feedback-confirm-title">{{ confirmState.title }}</h3>
      <p id="feedback-confirm-message" class="confirm-message" data-testid="feedback-confirm-message">{{ confirmState.message }}</p>
      <div class="confirm-actions">
        <button autofocus class="key" data-testid="feedback-confirm-cancel" @click="cancelConfirm">取消</button>
        <button class="btn btn-danger" data-testid="feedback-confirm-ok" :disabled="busy" @click="onConfirmOk">{{ confirmState.confirmLabel }}</button>
      </div>
    </dialog>
  </section>
</template>
