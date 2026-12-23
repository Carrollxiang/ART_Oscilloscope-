<script setup lang="ts">
import { computed } from 'vue';
import { activeFitted as fitted, activeFittedAgeMs, connectionInfo, refreshState, scope } from '../store';
import { openTool } from '../workspace';
import { describeDeviceState, sourceLabel, formatAgeSeconds, formatClock, formatNumber, type Tone } from '../format';

const device = computed(() => scope.state?.device.known ? scope.state.device : null);
const measurement = computed(() => scope.state?.measurement.known ? scope.state.measurement : null);
const feedback = computed(() => scope.state?.feedback.known ? scope.state.feedback : null);
const devInfo = computed(() => describeDeviceState(!!device.value, device.value?.state ?? ''));
const instanceFull = computed(() => {
  if (!scope.bootDone) return '读取中…';
  return scope.state?.instance_id || '未知';
});

const serviceState = computed<{ text: string; tone: Tone }>(() => {
  if (!scope.bootDone) return { text: '读取服务状态中…', tone: 'info' };
  if (!scope.state) return { text: '服务状态未知', tone: 'unknown' };
  if (scope.state.running === true) return { text: '服务运行中', tone: 'ok' };
  if (scope.state.running === false) return { text: '服务已停止', tone: 'danger' };
  return { text: '运行状态未知', tone: 'unknown' };
});
</script>

<template>
  <div class="tools-grid running-detail" data-testid="run-details">
    <section class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>后台服务</h2><strong :class="'state-' + serviceState.tone" data-testid="service-running">{{ serviceState.text }}</strong>
        <span class="grow"></span>
        <button class="key" :disabled="scope.stateRefreshing" @click="refreshState()">{{ scope.stateRefreshing ? '读取中…' : '刷新状态' }}</button>
      </header>
      <dl class="facts">
        <dt>服务实例</dt><dd class="mono" data-testid="service-instance">{{ instanceFull }}</dd>
        <dt>显示连接</dt><dd :class="'state-' + connectionInfo.tone">{{ connectionInfo.label }}</dd>
        <dt>最近消息</dt><dd class="mono">{{ scope.wsLastMessageAt ? formatClock(scope.wsLastMessageAt) : '—' }}</dd>
        <dt>状态读取</dt><dd class="mono">{{ scope.stateLoadedAt ? formatClock(scope.stateLoadedAt) : '—' }}</dd>
      </dl>
      <p class="pane-foot">关闭页面不会停止后台采集。断连或请求超时后，页面不会自动重试写入。</p>
    </section>
    <section class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>设备与采集</h2><strong :class="'state-' + devInfo.tone">{{ devInfo.label }}</strong>
        <span class="grow"></span>
        <button class="inline-key" @click="openTool('device')">采集设置 ↗</button>
      </header>
      <dl class="facts">
        <dt>采集来源</dt><dd data-testid="device-source">{{ device?.source ? sourceLabel(device.source) : '未知' }}</dd>
        <dt>生效配置</dt><dd>{{ device?.active?.device_name || '—' }} · <span data-testid="config-revision">设备版本 {{ device ? 'v' + device.config_revision : '—' }}</span></dd>
        <dt>代次</dt><dd class="mono">{{ device?.generation ?? '—' }}</dd>
        <dt>设备输出许可</dt><dd data-testid="reported-output">{{ device?.output_allowed === true ? '允许' : device?.output_allowed === false ? '禁止' : '未知' }}</dd>
        <template v-if="device?.incident_id"><dt>故障事件</dt><dd class="warning">{{ device.incident_id }} · 恢复尝试 {{ device.recovery_attempt }}</dd></template>
      </dl>
      <p class="pane-foot">{{ device?.message || '暂无设备状态说明' }}</p>
    </section>
    <section class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>测量与帧</h2>
        <span class="grow"></span>
        <button class="inline-key" @click="openTool('measurements')">测量编辑 ↗</button>
      </header>
      <dl class="facts">
        <dt>生效测量</dt><dd>{{ measurement ? measurement.specs.length + ' 项 · v' + measurement.revision : '未知' }}</dd>
        <dt>最新测量帧</dt><dd data-testid="latest-frame-summary">{{ fitted ? '#' + fitted.sequence_num + ' · ' + sourceLabel(fitted.source) : '尚无匹配当前代次和版本的读数' }}</dd>
        <dt>当前帧龄</dt><dd class="mono">{{ activeFittedAgeMs !== null ? formatAgeSeconds(activeFittedAgeMs / 1000) : '—' }}</dd>
        <dt>处理延迟</dt><dd class="mono">{{ fitted ? formatNumber(fitted.pipeline_latency_ms, 3) + ' ms' : '—' }}</dd>
      </dl>
      <p class="pane-foot">趋势使用当前页面收到的显示样本。刷新页面会清空历史。</p>
    </section>
    <section class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>反馈任务</h2>
        <span class="grow"></span>
        <button class="inline-key" @click="openTool('feedback')">反馈任务管理 ↗</button>
      </header>
      <dl class="facts">
        <dt>运行 / 全部</dt><dd class="mono" data-testid="feedback-summary">{{ feedback ? feedback.running_count + ' / ' + feedback.total_count : '反馈状态未知' }}</dd>
        <dt>已暂停</dt><dd>{{ feedback?.workers?.filter(w => w.status === 'paused').length ?? '—' }}</dd>
        <dt>空闲</dt><dd>{{ feedback?.workers?.filter(w => w.status === 'idle').length ?? '—' }}</dd>
        <dt>发送错误</dt><dd>{{ feedback?.workers?.filter(w => w.sender_error).length ?? '—' }}</dd>
      </dl>
      <p class="pane-foot">人工放行只提交请求，实际运行状态与输出许可由服务端分别确认。</p>
    </section>
  </div>
</template>
