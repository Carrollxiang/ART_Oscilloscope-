<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { historyFor, refreshState, scope, trendFor } from '../store';
import { formatNumber } from '../format';
import { HOUR, MINUTE, intervalStart, type PlotPoint } from '../watchHistory';
import {
  clockText, connected, desk, displayName, focusRow, openTool, showPage,
  sourceText, statusText, usableMinute, watchRows, workers, type WatchRow,
} from '../workspace';
import HistoryChart from './HistoryChart.vue';

const query = ref('');
const findRows = computed(() => {
  const name = query.value.trim().toLowerCase();
  if (!name) return [];
  const exact = watchRows.value.filter(({ worker: w }) =>
    [w.worker_id, w.measurement_key].some(id => id.toLowerCase() === name));
  return exact.length ? exact : watchRows.value.filter(({ worker: w }) =>
    [w.worker_id, w.measurement_key, displayName(w.measurement_key)].some(v => v.toLowerCase().includes(name)));
});
function findNext() {
  const matches = findRows.value;
  if (!matches.length) return;
  const index = matches.findIndex(r => r.worker.worker_id === focused.value?.worker_id);
  choose(matches[(index + 1) % matches.length]);
}

const inspected = ref<PlotPoint | null>(null);
const pinned = ref<number | null>(null);
const sample = ref<PlotPoint | null>(null);
const now = computed(() => scope.nowPerf);
const fb = computed(() => scope.state?.feedback);
const groups = computed(() => {
  const rows = watchRows.value;
  // 运行中绝不按误差/状态重新排序。分列后先纵向阅读，左右两列列宽一致。
  if (rows.length <= 15) return [rows];
  const split = Math.ceil(rows.length / 2);
  return [rows.slice(0, split), rows.slice(split)];
});
const rowCount = computed(() => groups.value[0].length);
const hasRatio = computed(() => watchRows.value.some(r => r.ratio));
const idList = computed<string[]>((prev) => {
  const ids = workers.value.map(worker => worker.worker_id);
  return prev?.length === ids.length && prev.every((id, i) => id === ids[i]) ? prev : ids;
});
const range = computed(() => {
  const end = now.value;
  const ids = idList.value;
  let first = end;
  for (const id of ids) {
    const t = historyFor(id)?.minutes[0]?.t;
    if (t !== undefined) first = Math.min(first, t);
  }
  // 新打开时先展示已观察的时段，避免一分钟的读数挤在 8h 图右端。
  const start = Math.max(end - desk.hours * HOUR, Math.min(first, end - MINUTE));
  const seconds = end - start <= 10 * MINUTE;
  const points = new Map<string, readonly PlotPoint[]>();
  for (const id of ids) {
    const h = historyFor(id);
    if (!h) continue;
    points.set(id, seconds ? h.seconds(start, end) : h.minutes.filter(m => m.t >= start));
  }
  return { start, end, seconds, points, gap: seconds ? 1100 : MINUTE + 100 };
});
const focused = computed(() => focusRow.value?.worker);
const history = computed(() => focused.value ? range.value.points.get(focused.value.worker_id) ?? [] : []);
const minute = computed(() => {
  const t = inspected.value?.t ?? pinned.value;
  return usableMinute(t, range.value.start, now.value) ? intervalStart(t, MINUTE) : null;
});
const shortStart = computed(() => minute.value ?? now.value - MINUTE);
const shortPoints = computed(() => {
  const row = focusRow.value;
  if (!row || !connected.value) return [];
  const h = historyFor(row.worker.worker_id);
  if (!h) return [];
  if (minute.value !== null) return h.seconds(minute.value, minute.value + MINUTE - 1);
  // 只为最近有匹配目标的显示点绘制参考线，不把新目标铺到修改之前。
  const points = trendFor(row.worker.measurement_key)?.points ?? [];
  const recent = h.recent(points, now.value);
  if (!recent) return [];
  const out: PlotPoint[] = [];
  for (let i = points.length - 1; i >= 0 && points[i].t >= recent.first; --i) {
    const { t, v } = points[i];
    out.push({ t, v, low: v, high: v, target: row.worker.preset_value });
  }
  return out.reverse();
});

const guideOpen = ref(false);
function updateGuide(key: 'biasGuide' | 'sigmaGuide', e: Event) {
  const input = e.target as HTMLInputElement;
  const value = input.valueAsNumber;
  if (Number.isFinite(value) && value >= 0) desk[key] = value;
  else input.value = String(desk[key]);
}
function summary(row: WatchRow) {
  const w = row.worker;
  if (!connected.value) return '连接未确认 · 仅显示最近一次状态';
  if (w.sender_error || w.stop_reason) return w.sender_error || w.stop_reason;
  if (!row.spec) return '订阅项未生效';
  if (!row.recent) return '近 60 秒无有效测量';
  const bias = row.biased ? (row.delta! > 0 ? '均值偏高' : '均值偏低') : '';
  return [bias, row.noisy ? '波动偏大' : '', row.recent.count + ' 个显示点'].filter(Boolean).join(' · ');
}
function formatValue(value: number | null, digits = 4) {
  if (value === null || !Number.isFinite(value)) return '—';
  return Math.abs(value) >= 100 ? value.toPrecision(5) : value.toFixed(digits);
}
function spread(row: WatchRow, n: number | null | undefined) {
  if (n == null) return '—';
  const value = Math.abs(n) * (row.ratio ? 1 : 1000);
  return value >= 1000 ? value.toFixed(0) : value.toFixed(row.ratio ? 4 : 1);
}
function direction(row: WatchRow) {
  if (row.delta === null || Number(spread(row, row.delta)) === 0) return '';
  return row.delta > 0 ? '高' : '低';
}
function color(row: WatchRow) {
  if (!connected.value) return desk.dark ? '#adb2ba' : '#757773';
  if (row.noisy) return desk.dark ? '#c8a9ff' : '#7343a0';
  if (row.biased) return desk.dark ? '#ff8e78' : '#b83625';
  if (row.paused) return desk.dark ? '#ebbc79' : '#99631c';
  return desk.dark ? '#94c9bc' : '#446f66';
}
function unpin() {
  pinned.value = null;
  inspected.value = null;
  sample.value = null;
}
function choose(row: WatchRow) {
  desk.workerId = row.worker.worker_id;
  unpin();
}
function pickMinute(point: PlotPoint) {
  pinned.value = point.t;
  inspected.value = null;
}
function inspectTime(point: PlotPoint | null) {
  if (pinned.value === null) inspected.value = point;
}
watch([() => focused.value?.worker_id, () => desk.hours,
  () => focused.value && historyFor(focused.value.worker_id)], unpin);
watch(now, () => {
  if (pinned.value !== null && !usableMinute(pinned.value, range.value.start, now.value)) unpin();
});

const inspection = computed(() => inspected.value ??
  (pinned.value === null ? null : history.value.find(p => p.t === pinned.value) ?? null));
const noData = computed(() => {
  if (!connected.value) return '等待状态流连接';
  if (!focusRow.value?.spec) return '未找到生效测量';
  if (scope.state?.device.state === 'stopped') return '等待启动采集';
  return '暂无有效测量';
});
const waitingText = computed(() => {
  if (!connected.value) return '当前显示上次收到的状态，连接恢复后更新。';
  if (!focusRow.value?.spec) return '请核对该任务的订阅标签和当前生效测量。';
  if (scope.state?.device.state === 'stopped') return '收到有效测量后开始绘制本场趋势。打开页面不会启动设备或放行输出。';
  return '等待匹配当前设备代次和测量版本的读数。';
});
</script>

<template>
  <section class="feedback-board" data-testid="feedback-overview" aria-label="反馈监控">
    <div class="board-tools">
      <h2>反馈监控</h2>
      <span class="board-tally" data-testid="watch-count">
        {{ !fb?.known ? '状态未知' : (connected ? '运行 ' : '上次运行 ') + fb.running_count + ' / ' + fb.total_count }}
      </span>
      <span class="divider"></span>
      <span class="board-caption">近 60 秒 · 测量均值相对目标的高低与波动 σ</span>
      <div class="guide-anchor">
        <button type="button" class="inline-key" data-testid="watch-guides" :aria-expanded="guideOpen" @click="guideOpen = !guideOpen">观察线</button>
        <div v-if="guideOpen" class="guide-popover" @keydown.esc="guideOpen = false">
          <div class="tool-line"><strong>电压观察线</strong><button class="inline-key" @click="guideOpen = false">完成</button></div>
          <label>均值偏离 ≥ <input type="number" step="any" min="0" :value="desk.biasGuide" data-testid="bias-guide" @change="updateGuide('biasGuide', $event)"> mV</label>
          <label>波动 σ ≥ <input type="number" step="any" min="0" :value="desk.sigmaGuide" data-testid="sigma-guide" @change="updateGuide('sigmaGuide', $event)"> mV</label>
          <p>0 关闭该提示。仅影响本页的运行中电压项，不修改 PID、输出许可或比值项。</p>
        </div>
      </div>
      <span class="grow"></span>
      <form v-if="workers.length > 15" class="probe-query worker-finder" @submit.prevent="findNext">
        <input v-model="query" type="text" autocomplete="off" placeholder="查找任务 / 标签 / 名称"
          data-testid="watch-search" aria-label="查找任务、测量标签或名称" @keydown.esc="query = ''" />
        <button type="submit" class="inline-key" :disabled="!findRows.length" title="回车定位，下次回车跳到下一项" aria-label="定位匹配任务">
          <span v-if="query" class="mono">{{ findRows.length }}</span> ↵
        </button>
      </form>
      <span class="board-caption">趋势上限</span>
      <div class="segments" role="group" aria-label="反馈趋势时长">
        <button v-for="h in [1, 4, 8]" :key="h" :aria-pressed="desk.hours === h" :data-testid="'watch-hours-' + h" @click="desk.hours = h">{{ h }} h</button>
      </div>
    </div>

    <div v-if="!fb?.known || !workers.length" class="surface watch-empty">
      <h3>{{ fb?.known ? '当前没有反馈任务' : '反馈状态尚未确认' }}</h3>
      <p>{{ fb?.known ? '可在反馈任务管理中选择已生效的测量项，建立订阅。' : '等待服务端的反馈快照。状态未知时无法判断运行情况。' }}</p>
      <button v-if="fb?.known" class="key" @click="openTool('feedback')">反馈任务管理</button>
      <button v-else class="key" :disabled="scope.stateRefreshing" @click="refreshState()">重新读取状态</button>
      <button class="key" @click="showPage('scope')">查看示波器</button>
    </div>
    <template v-else-if="focusRow && focused">
      <div class="watch-banks" :class="{ single: groups.length === 1, sparse: rowCount < 7 }" :style="{ '--bank-rows': rowCount }">
        <div v-for="(group, index) in groups" :key="index" class="surface watch-bank">
          <div class="watch-row watch-heading grain">
            <span>任务</span><span>测量通道</span><span>状态</span><span>{{ hasRatio ? '目标' : '目标 V' }}</span>
            <span title="反馈任务最近收到的订阅值，暂停时也可能更新">{{ hasRatio ? '实收' : '实收 V' }}</span>
            <span title="最近 60 秒有效测量均值 − 当前目标">{{ hasRatio ? '偏离' : '偏离 mV' }}</span>
            <span title="最近 60 秒有效测量值的标准差">{{ hasRatio ? 'σ' : 'σ mV' }}</span><span>测量趋势</span>
          </div>
          <button v-for="row in group" :key="row.worker.worker_id" type="button" class="watch-row"
            :aria-pressed="focused.worker_id === row.worker.worker_id"
            :data-testid="'watch-row-' + row.worker.worker_id" :data-tag="row.worker.measurement_key"
            :data-status="row.worker.status" :data-bias="row.biased" :data-noise="row.noisy"
            :title="[row.worker.worker_id, displayName(row.worker.measurement_key), row.worker.measurement_key, sourceText(row.spec), summary(row)].join(' · ')"
            @click="choose(row)">
            <span class="watch-id mono">{{ row.worker.worker_id }}</span>
            <span class="watch-alias">
              <small>{{ row.worker.measurement_key }}</small>
              <span v-if="displayName(row.worker.measurement_key) !== row.worker.measurement_key">{{ displayName(row.worker.measurement_key) }}</span>
              <span v-else>{{ sourceText(row.spec) }}</span>
              <em v-if="row.ratio">比值</em>
            </span>
            <span class="watch-state" :class="[connected ? row.worker.status : 'unknown', { issue: row.issue }]">
              <i aria-hidden="true"></i>{{ connected ? statusText(row.worker.status) : '待连' }}
            </span>
            <span class="mono" :title="row.ratio ? '比值，无单位' : '设定值 / V'">{{ formatValue(row.worker.preset_value) }}</span>
            <strong class="mono" :title="row.ratio ? '最近收到的比值' : 'Worker 最近收到的电压 / V'">{{ formatValue(row.worker.last_value) }}</strong>
            <span class="watch-number" :class="{ biased: row.biased }">
              <small>{{ direction(row) }}</small><span class="mono">{{ spread(row, row.delta) }}</span>
            </span>
            <span class="watch-number mono" :class="{ noisy: row.noisy }">{{ spread(row, row.recent?.sigma) }}</span>
            <span class="spark-slot">
              <HistoryChart style-type="spark" :label="row.worker.worker_id + ' 的测量趋势'" :color="color(row)"
                :points="range.points.get(row.worker.worker_id) ?? []" :start="range.start" :end="range.end"
                :gap="range.gap" />
            </span>
          </button>
        </div>
      </div>

      <section class="surface watch-detail" :class="{ awaiting: !history.length }" data-testid="watch-detail" :data-worker="focused.worker_id">
        <header class="detail-head grain">
          <span class="mono focus-id">{{ focused.worker_id }}</span>
          <strong>{{ displayName(focused.measurement_key) }}</strong>
          <span class="mono">{{ focused.measurement_key }}</span>
          <span>{{ sourceText(focusRow.spec) }}</span>
          <span class="grow"></span>
          <span class="detail-note" :class="{ biased: focusRow.biased, noisy: focusRow.noisy, warning: focusRow.paused }" :title="summary(focusRow)">{{ summary(focusRow) }}</span>
          <button type="button" class="key" data-testid="watch-manage" @click="openTool('feedback')">管理任务</button>
          <button type="button" class="key locate-key" data-testid="watch-diagnose" :disabled="!focusRow.spec" @click="showPage('scope', true)">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="7"/><path d="M12 2v5m0 10v5M2 12h5m10 0h5"/></svg>定位波形
          </button>
        </header>
        <div v-if="!history.length || rowCount < 7" class="worker-facts" :class="{ 'facts-large': rowCount < 7 }" data-testid="watch-facts">
          <div>
            <span>订阅测量</span>
            <strong>{{ focused.measurement_key }} · {{ focusRow.spec?.feature ?? '未生效' }}</strong>
            <small>{{ sourceText(focusRow.spec) }}</small>
          </div>
          <div>
            <span>设定值</span>
            <strong>{{ formatValue(focused.preset_value) }}{{ focusRow.ratio ? '' : ' V' }}</strong>
            <small>死区 {{ formatNumber(focused.deadband, 6) }}{{ focusRow.ratio ? '' : ' V' }}</small>
          </div>
          <div>
            <span>锁定参数 · PID v{{ focused.pid_revision }}</span>
            <strong>P {{ formatNumber(focused.kp) }}　I {{ formatNumber(focused.ki) }}　D {{ formatNumber(focused.kd) }}</strong>
            <small>积分上限 {{ formatNumber(focused.i_limit) }}　输出上限 {{ formatNumber(focused.output_limit) }}</small>
          </div>
          <div>
            <span>输出链路</span>
            <strong>{{ focused.chain_type && focused.chain_type !== 'none' ? focused.chain_type.toUpperCase() : '无输出目标' }}</strong>
            <small :title="focused.target_info">{{ focused.target_info || '—' }}</small>
          </div>
          <div>
            <span>已处理帧</span>
            <strong>{{ focused.frames_processed }}</strong>
            <small>跳过 {{ focused.frames_skipped }}　合并 {{ focused.frames_coalesced }}</small>
          </div>
        </div>
        <div v-if="!history.length" class="waiting-strip" data-testid="watch-awaiting">
          <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/></svg>
          <strong>{{ noData }}</strong>
          <span>{{ waitingText }}</span>
          <span class="grow"></span>
          <button v-if="scope.state?.device.state === 'stopped'" type="button" class="key" @click="openTool('device')">查看设备配置</button>
          <button v-else-if="!focusRow.spec" class="key" @click="openTool('measurements')">检查订阅测量</button>
        </div>
        <div v-else class="history-pair">
          <div class="history-slot">
            <div class="plot-caption">
              <strong>测量{{ focusRow.ratio ? '比值' : ' / V' }}</strong>
              <span><i class="line-mean"></i>{{ range.seconds ? '秒' : '分钟' }}均值</span>
              <span><i class="line-band"></i>最小–最大</span>
              <span><i class="line-goal"></i>当时目标</span>
              <span class="plot-help">{{ pinned === null ? '单击选取一分钟' : '已固定分钟' }}</span>
              <span class="grow"></span>
              <span v-if="inspection" class="mono">{{ clockText(inspection.t, range.seconds) }} · {{ formatValue(inspection.v) }}</span>
              <span v-else class="mono">目标 {{ formatValue(focused.preset_value) }}</span>
            </div>
            <div class="history-box">
              <HistoryChart style-type="long" :points="history" :label="focused.worker_id + ' 本次实验趋势'"
                :start="range.start" :end="range.end" :gap="range.gap" :empty="noData" :cursor="inspection?.t"
                @inspect="inspectTime" @pick="pickMinute" />
            </div>
          </div>
          <div class="history-slot">
            <div class="plot-caption">
              <strong>{{ minute === null ? '最近 60 秒' : clockText(minute) + ' · 秒均值' }}{{ focusRow.ratio ? ' · 比值' : ' / V' }}</strong>
              <span class="grow"></span>
              <span v-if="sample" class="mono">{{ clockText(sample.t, true) }} · {{ formatValue(sample.v) }}</span>
              <span v-else-if="minute === null" class="mono">均值 {{ formatValue(focusRow.recent?.mean ?? null) }}</span>
              <button v-if="pinned !== null" class="inline-key" data-testid="watch-now" @click="unpin">回到最新</button>
            </div>
            <div class="history-box">
              <HistoryChart style-type="short" :points="shortPoints" :label="focused.worker_id + ' 分钟细节'"
                :start="shortStart" :end="shortStart + MINUTE" :gap="minute === null ? 3000 : 1100"
                :cursor="sample?.t" :empty="minute === null ? noData : '这分钟无有效测量'" @inspect="sample = $event"/>
            </div>
          </div>
        </div>
      </section>
      <footer class="desk-foot">
        <span>观察线　偏离 {{ desk.biasGuide ? formatNumber(desk.biasGuide, 2) + ' mV' : '关闭' }}　·　σ {{ desk.sigmaGuide ? formatNumber(desk.sigmaGuide, 2) + ' mV' : '关闭' }}</span>
        <span v-if="hasRatio">目标与实收 V，偏离与 σ mV · 比值项无单位</span>
        <span v-if="history.length">缩略图中线为目标 · ±30 mV{{ hasRatio ? ' 或 ±0.03' : '' }}，超出时标注倍数</span>
        <span class="grow"></span><span>显示采样 · 刷新后清空历史</span>
      </footer>
    </template>
  </section>
</template>
