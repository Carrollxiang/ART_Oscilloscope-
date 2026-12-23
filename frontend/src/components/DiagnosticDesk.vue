<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { isRatioFeature } from '../drafts';
import { channelColor, channelLabel, formatNumber, formatReading } from '../format';
import { activeSpecs, readingForTag, scope, trendFor } from '../store';
import type { MeasurementSpecDto } from '../types';
import {
  connected, desk, displayName, goToWorker, openTool, selectActive,
  sourceText, specsByTag, statusText, subscriptions, workers,
} from '../workspace';
import { asPoints, MINUTE } from '../watchHistory';
import HistoryChart from './HistoryChart.vue';
import WaveformCanvas from './WaveformCanvas.vue';

const boardTag = computed(() => scope.selectionOrigin === 'active' ? scope.selectedMeasurementTag : null);
const selection = computed(() => specsByTag.value.get(boardTag.value ?? ''));
const grouping = (m: MeasurementSpecDto) => isRatioFeature(m.feature) ? '比值' : channelLabel(m.channel);
const channelGroups = computed(() => [...new Set(activeSpecs.value.map(grouping))]
  .sort((a, b) => a.localeCompare(b, 'en', { numeric: true })));
const group = ref('');
const activeGroup = computed(() => selection.value ? grouping(selection.value) :
  channelGroups.value.includes(group.value) ? group.value : channelGroups.value[0]);
const rows = computed(() => activeSpecs.value.filter(spec => grouping(spec) === activeGroup.value)
  .sort((a, b) => a.start_ms - b.start_ms));
const pins = ref<string[]>(['', '']);
const preview = ref('');
const chooseSlot = ref(false);
const initialized = ref(false);
const available = computed(() => activeSpecs.value.map(spec => spec.tag));
const tagList = computed(() => JSON.stringify(available.value));
function refill() {
  const valid = available.value;
  if (!valid.length) return;
  if (!initialized.value && scope.bootDone) {
    const first = workers.value.find(w => valid.includes(w.measurement_key))?.measurement_key ?? valid[0];
    const second = workers.value.find(w => valid.includes(w.measurement_key) && w.measurement_key !== first)?.measurement_key;
    pins.value = [first, second ?? valid.find(tag => tag !== first) ?? ''];
    initialized.value = true;
  }
  pins.value = pins.value.map(tag => valid.includes(tag) ? tag : '');
  const active = boardTag.value;
  if (active && valid.includes(active) && !pins.value.includes(active)) preview.value = active;
  if (!valid.includes(preview.value) || pins.value.includes(preview.value)) {
    preview.value = valid.find(tag => !pins.value.includes(tag)) ?? '';
  }
}
watch([tagList, boardTag, () => scope.bootDone], refill, { immediate: true });
function pin(tag: string, index: number) {
  const previous = pins.value[index];
  pins.value[index] = tag;
  preview.value = previous;
  chooseSlot.value = false;
  refill();
}
function togglePin(i: number) {
  if (i < 2) { pin('', i); return; }
  const empty = pins.value.indexOf('');
  if (empty < 0) chooseSlot.value = !chooseSlot.value;
  else pin(preview.value, empty);
}
const slotNames = ['A', 'B', '预览'];
const slots = computed(() => {
  const hint = desk.hoveredTag;
  const showHint = hint && !pins.value.includes(hint) && specsByTag.value.has(hint) && !chooseSlot.value;
  return [...pins.value, showHint ? hint : preview.value];
});
watch([boardTag, () => desk.page, () => desk.tool], () => {
  if (desk.page !== 'scope' || desk.tool) return;
  void nextTick(() => {
    const row = document.querySelector<HTMLElement>('.index-list .linked-focus');
    if (!row || !row.parentElement) return;
    const scroller = row.parentElement;
    const { top, bottom } = row.getBoundingClientRect();
    const box = scroller.getBoundingClientRect();
    if (top < box.top) scroller.scrollTop -= box.top - top;
    else if (bottom > box.bottom) scroller.scrollTop += bottom - box.bottom;
  });
});
const monitors = computed(() => slots.value.map((tag, i) => {
  const spec = specsByTag.value.get(tag);
  const links = subscriptions.value.get(tag) ?? [];
  const ref = links.find(w => w.worker_id === desk.workerId) ?? links[0];
  const visible = desk.page === 'scope' && !desk.tool;
  const points = visible ? asPoints(trendFor(tag)?.points ?? [], scope.nowPerf - MINUTE, ref?.preset_value ?? null) : [];
  return { tag, i, spec, points, ref, name: slotNames[i] };
}));
const related = computed(() => {
  const m = selection.value;
  if (!m) return [];
  if (isRatioFeature(m.feature)) return [m.numerator_tag, m.denominator_tag];
  return activeSpecs.value.filter(r => isRatioFeature(r.feature)
    ? r.numerator_tag === m.tag || r.denominator_tag === m.tag
    : r.channel !== m.channel && (r.end_ms || Infinity) > m.start_ms && (m.end_ms || Infinity) > r.start_ms
  ).map(r => r.tag);
});
const links = computed(() => subscriptions.value.get(boardTag.value ?? '') ?? []);
const task = computed(() => links.value.find(w => w.worker_id === desk.workerId) ?? links.value[0]);

function chooseGroup(name: string) {
  group.value = name;
  const first = activeSpecs.value.find(spec => grouping(spec) === name);
  if (first && name !== activeGroup.value) selectActive(first.tag);
}
function choose(tag: string) {
  chooseSlot.value = false;
  selectActive(tag);
}
function reading(m: MeasurementSpecDto): string {
  const r = readingForTag(m.tag);
  if (r.kind === 'value') return formatReading(r.value, m.feature);
  return r.kind === 'invalid' ? '无效' : '—';
}
function previewColor(m: MeasurementSpecDto): string {
  if (desk.dark) return isRatioFeature(m.feature) ? '#c1aeff' : channelColor(m.channel);
  const colors = ['#197099', '#945910', '#25734f', '#9c4569', '#107667', '#ab4a27', '#764fa2', '#886d08',
    '#345fb3', '#93546a', '#587110', '#a35423', '#167883', '#8846a9', '#b13c55', '#506b9f'];
  return isRatioFeature(m.feature) ? '#7554a4' : colors[m.channel];
}
function keyClass(tag: string) {
  return { 'linked-focus': tag === boardTag.value, 'linked-hover': desk.hoveredTag === tag };
}
function linkedId(tag: string) {
  return subscriptions.value.get(tag)?.map(w => w.worker_id).join(' · ') || '—';
}
function manage() {
  if (task.value) desk.workerId = task.value.worker_id;
  openTool('feedback');
}
function workerNumber(n: number | null): string {
  return n === null ? '—' : formatNumber(n, 5) + (selection.value && isRatioFeature(selection.value.feature) ? '' : ' V');
}
</script>

<template>
  <section class="diagnostic-desk" data-testid="diagnostic-desk" aria-label="波形诊断">
    <div class="diagnostic-grid">
      <WaveformCanvas />
      <section v-show="desk.tool !== 'measurements'" class="surface small-scopes" aria-label="小示波器">
        <header class="instrument-bar grain">
          <h2>趋势监视</h2><span class="grow"></span><span>最近 60 秒</span>
          <button type="button" class="inline-key" data-testid="open-trends" @click="openTool('trends')">多路趋势</button>
        </header>
        <div class="mini-slots">
          <div v-for="m in monitors" :key="m.i" class="mini-slot" :class="keyClass(m.tag)" :data-slot="m.name"
            @mouseenter="desk.hoveredTag = m.tag" @mouseleave="desk.hoveredTag = ''">
            <template v-if="m.spec">
              <button type="button" class="mini-content" :data-testid="'monitor-' + m.tag" :aria-pressed="boardTag === m.tag"
                :title="displayName(m.tag) + ' · ' + sourceText(m.spec)" @click="choose(m.tag)" @dblclick="selectActive(m.tag, true)">
                <span class="mini-label">
                  <i class="channel-stroke" :style="{ backgroundColor: previewColor(m.spec) }"></i>
                  <b class="mono">{{ m.tag }}</b><span>{{ grouping(m.spec) }}</span>
                  <span v-if="!isRatioFeature(m.spec.feature)">{{ m.spec.start_ms }}–{{ m.spec.end_ms || '尾' }} ms</span>
                  <span v-if="m.ref" class="goal-ref" :title="'当前设定参考 ' + m.ref.preset_value"><i class="line-goal"></i>{{ m.ref.worker_id }}</span>
                  <span class="grow"></span><span>{{ m.i < 2 ? '固定 ' + m.name : m.name }}</span>
                </span>
                <span class="mini-value"><span>{{ displayName(m.tag) }}</span><strong class="mono">{{ reading(m.spec) }}</strong></span>
                <span class="mini-canvas">
                  <HistoryChart style-type="mini" :label="m.tag + ' 测量趋势，虚线为当前目标参考'"
                    :points="m.points" :color="previewColor(m.spec)" :start="scope.nowPerf - MINUTE" :end="scope.nowPerf" :gap="3000" />
                </span>
              </button>
              <button type="button" class="pin-key" :aria-label="(m.i < 2 ? '取消固定 ' : '固定 ') + m.tag" :aria-pressed="m.i < 2"
                :data-testid="'pin-' + m.i" @click="togglePin(m.i)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 3l6 6-3 1-4 4-.5 4-8-8 4-.5 4-4zM9.5 14.5 3 21"/></svg>
              </button>
            </template>
            <div v-else class="mini-empty">
              <button v-if="m.i < 2 && preview" class="key" @click="pin(preview, m.i)">固定 {{ preview }} 到 {{ m.name }}</button>
              <span v-else>{{ m.i < 2 ? '固定屏 ' + m.name : '预览屏' }} · 等待其他测量项</span>
            </div>
            <div v-if="m.i === 2 && chooseSlot && m.spec" class="replace-pin">
              <span>替换固定屏</span>
              <button v-for="(tag, i) in pins" :key="i" type="button" class="key" @click="pin(m.tag, i)">{{ slotNames[i] }} · {{ tag }}</button>
              <button type="button" class="inline-key" @click="chooseSlot = false">取消</button>
            </div>
          </div>
        </div>
      </section>

      <section v-show="desk.tool !== 'measurements'" class="surface measurement-index" aria-label="已生效测量通道">
        <header class="instrument-bar grain">
          <h2>测量通道</h2><span>{{ rows.length }} / {{ activeSpecs.length }}</span><span class="grow"></span>
          <div class="segments" role="group" aria-label="按通道查看">
            <button type="button" v-for="name in channelGroups" :key="name" :aria-pressed="activeGroup === name" @click="chooseGroup(name)">{{ name }}</button>
          </div>
        </header>
        <div v-if="!rows.length" class="mini-empty">暂无已生效测量
          <button class="key" @click="openTool('measurements')">打开测量编辑</button>
        </div>
        <template v-else>
          <div class="index-row index-heading">
            <span>标签</span><span>测量名称</span><span>特征</span><span>窗口 / ms 或来源</span><span>测量值</span><span>小屏</span><span>订阅</span>
          </div>
          <div class="index-list">
            <button v-for="m in rows" :key="m.tag" type="button" class="index-row" :class="keyClass(m.tag)" :data-testid="'index-' + m.tag"
              :title="[displayName(m.tag),m.tag,sourceText(m),linkedId(m.tag)].join(' · ')" :aria-pressed="boardTag === m.tag"
              @mouseenter="desk.hoveredTag = m.tag" @mouseleave="desk.hoveredTag = ''"
              @click="choose(m.tag)" @dblclick="selectActive(m.tag, true)">
              <b class="mono"><i class="channel-stroke" :style="{ backgroundColor: previewColor(m) }"></i>{{ m.tag }}</b>
              <span>{{ displayName(m.tag) }}</span>
              <span>{{ m.feature }}</span>
              <span class="mono">{{ isRatioFeature(m.feature) ? sourceText(m) : m.start_ms + '–' + (m.end_ms || '帧尾') }}</span>
              <strong class="mono">{{ reading(m) }}</strong>
              <span>{{ slotNames[slots.indexOf(m.tag)] ?? '—' }}</span>
              <span class="mono" :class="{ 'worker-link': subscriptions.has(m.tag) }">{{ linkedId(m.tag) }}</span>
            </button>
          </div>
        </template>
        <div v-if="related.length && rows.length < 6" class="related-list">
          <span>{{ selection && isRatioFeature(selection.feature) ? '分子、分母' : '相交时间窗与关联比值' }}</span>
          <button class="small-key mono" v-for="t in related" :key="t" @click="choose(t)">{{ t }}</button>
        </div>
      </section>

      <section v-show="desk.tool !== 'measurements'" class="surface watch-link" data-testid="diagnosis-worker">
        <header class="instrument-bar grain">
          <h2>反馈任务</h2><span class="grow"></span><button class="inline-key" @click="manage">反馈任务管理</button>
        </header>
        <div v-if="!scope.state?.feedback.known" class="mini-empty">等待反馈状态</div>
        <div v-else-if="!task" class="mini-empty">
          <span>{{ boardTag ? boardTag + ' 没有反馈订阅' : '选择测量项查看对应订阅' }}</span>
          <button v-if="workers.length" type="button" class="key" @click="goToWorker(desk.workerId)">返回反馈监控</button>
        </div>
        <template v-else>
          <div v-if="links.length > 1" class="related-list">
            <button v-for="w in links" :key="w.worker_id" class="small-key" :aria-pressed="w.worker_id === task.worker_id"
              @click="desk.workerId = w.worker_id">{{ w.worker_id }}</button>
          </div>
          <button type="button" class="worker-info linked-focus" :data-testid="'diagnosis-task-' + task.worker_id" @click="goToWorker(task.worker_id)">
            <span><b class="mono">{{ task.worker_id }}</b> {{ task.chain_type && task.chain_type !== 'none' ? task.chain_type.toUpperCase() : '无输出目标' }}<i class="grow"></i>
              <strong :class="{ warning: task.status === 'paused' }">{{ connected ? statusText(task.status) : '等待连接' }}</strong>
            </span>
            <span>订阅 <strong class="mono">{{ task.measurement_key }}</strong> {{ sourceText(selection) }}</span>
            <span>最近收到 <strong class="mono">{{ workerNumber(task.last_value) }}</strong></span>
            <span class="goal-ref"><i class="line-goal"></i>当前设定 <strong class="mono">{{ workerNumber(task.preset_value) }}</strong></span>
            <span>反馈误差 · 目标 − 实收 <strong class="mono">{{ workerNumber(task.last_error) }}</strong></span>
            <small v-if="task.sender_error || task.stop_reason">{{ task.sender_error || task.stop_reason }}</small>
            <span class="worker-link">查看这一路的长期趋势 →</span>
          </button>
        </template>
      </section>
    </div>
    <footer v-show="desk.tool !== 'measurements'" class="desk-foot">
      <span>单击关联 · 双击定位 · 拖动查区间 · Shift + 拖动平移 · 滚轮缩放</span>
      <span class="grow"></span><span>主图显示当前帧，历史趋势不回放波形</span>
    </footer>
  </section>
</template>
