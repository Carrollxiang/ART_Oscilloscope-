<script setup lang="ts">
/**
 * 顶部状态栏：服务实例、mock/真实模式、连接状态、设备状态与代次/revision。
 * 所有信息来自权威 state 投影；未知一律显示“未知”，不默认为健康/空闲。
 */
import { computed } from 'vue';
import { connectionInfo, reconnectStream, scope } from '../store';
import {
  desk, goToWorker, issueGroups, openTool, pageTitles, showPage, toolTitles, type Tool,
} from '../workspace';
import { describeDeviceState, modeInfo } from '../format';

const headerTools: { id: Tool; hint: string; icon: string }[] = [
  {
    id: 'device', hint: '设置采样率、量程与触发，测试设备通讯',
    icon: 'M3 7h3m5 0h10M3 17h10m5 0h3M11 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Zm7 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Z',
  },
  {
    id: 'measurements', hint: '在波形上调整测量窗口，编辑标量、比值和平台检查',
    icon: 'M7 3H4v18h3M17 3h3v18h-3M7 13h2l2-5 3 8 1.5-3H17',
  },
  {
    id: 'feedback', hint: '新增或管理反馈 Worker，编辑 PID 参数与输出目标',
    icon: 'M20 12a8 8 0 1 1-8-8M16 12a4 4 0 1 1-4-4M12 12l9-9m-4 0v4h4',
  },
  {
    id: 'config', hint: '保存或重读配置文件，恢复测量和反馈任务',
    icon: 'M3 7V5a1 1 0 0 1 1-1h5l3 3h8a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7Zm0 3h18',
  },
];

const device = computed(() => scope.state?.device ?? null);
const measurement = computed(() => scope.state?.measurement ?? null);

const devInfo = computed(() =>
  describeDeviceState(device.value?.known === true, device.value?.state ?? ''),
);
const mode = computed(() => modeInfo(scope.state?.mock ?? null));
const conn = computed(() => connectionInfo.value);

const modeRaw = computed(() => {
  if (scope.state?.mock === true) return 'mock';
  if (scope.state?.mock === false) return 'real';
  return 'unknown';
});

// 设备说明单独显示。停止态有服务端说明时避免重复显示“等待启动”。
const deviceLabel = computed(() =>
  devInfo.value.raw === 'stopped' && device.value?.message && device.value.known ? '已停止' : devInfo.value.label,
);

const wsTitle = computed(() => conn.value.detail);
</script>

<template>
  <header class="desk-header" data-testid="statusbar">
    <div class="workbar grain">
      <h1 class="desk-logo">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 14h5V6h6v12h5v-6h4"/></svg>
        ART Scope
      </h1>
      <nav class="segments" aria-label="监控与诊断">
        <button type="button" data-testid="tab-watch" :aria-pressed="!desk.tool && desk.page === 'watch'"
          title="查看反馈任务的运行状态、目标偏离和长期趋势" @click="showPage('watch')">{{ pageTitles.watch }}</button>
        <button type="button" data-testid="tab-scope" :aria-pressed="!desk.tool && desk.page === 'scope'"
          title="在示波器上查询电压、查看测量窗口和订阅任务" @click="showPage('scope')">{{ pageTitles.scope }}</button>
      </nav>
      <nav class="setting-keys" aria-label="设置与管理">
        <button v-for="tool in headerTools" :key="tool.id" type="button" class="tool-link" :title="tool.hint"
          :aria-pressed="desk.tool === tool.id" :data-testid="'open-' + tool.id" @click="openTool(tool.id)">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path :d="tool.icon" /></svg>
          {{ toolTitles[tool.id] }}
        </button>
      </nav>
      <div v-if="issueGroups.length" class="issue-list" role="group" aria-label="反馈状态，点击逐项定位">
        <button v-for="group in issueGroups" :key="group.key" type="button" :class="['issue-key', group.key]"
          :data-testid="'issue-' + group.key" :title="'点击定位 ' + group.nextId + (group.count > 1 ? '，再次点击查看下一项' : '')"
          @click="goToWorker(group.nextId)">
          <svg v-if="group.key === 'biased'" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17h4l5-6 4 2 5-9m-6 1 6-1 1 6"/></svg>
          <svg v-else-if="group.key === 'noisy'" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12h3l3-7 4 15 4-16 3 8h3"/></svg>
          <svg v-else-if="group.key === 'paused'" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14m8-14v14" stroke-width="3"/></svg>
          <b class="mono">{{ group.count }}</b> 项{{ group.label }}
        </button>
      </div>
      <span class="grow"></span>
      <button class="key theme-key" data-testid="theme-switch" :aria-label="desk.dark ? '切换到陶白色' : '切换到石墨色'" @click="desk.dark = !desk.dark">
        <svg v-if="desk.dark" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/></svg>
        <svg v-else viewBox="0 0 24 24" aria-hidden="true"><path d="M20.7 14.2A9 9 0 0 1 9.8 3.3a9 9 0 1 0 10.9 10.9Z"/></svg>
      </button>
    </div>
    <div class="service-line" data-testid="device-status" :data-device-known="!!device?.known">
      <span data-testid="service-mode" :data-mode="modeRaw" :class="['mode-label', modeRaw]">{{ mode.label }}</span>
      <span data-testid="connection-status" :data-connection="scope.wsStatus" :title="wsTitle" role="status" class="stream-badge">
        <i :class="['dot','tone-bg-' + conn.tone]" aria-hidden="true"></i>{{ conn.label }}
      </span>
      <button v-if="scope.wsStatus === 'closed'" class="inline-key" data-testid="reconnect-display" @click="reconnectStream">重新连接</button>
      <span class="divider"></span>
      <span v-if="scope.wsStatus !== 'open' && device?.known" class="warning">上次状态</span>
      <span class="device-line" data-testid="device-state" :data-state="devInfo.raw" :data-known="!!device?.known">
        <strong :class="'state-' + devInfo.tone">{{ devInfo.code }} · {{ deviceLabel }}</strong>
        <span data-testid="device-message" class="current-message" :title="device?.message">
          {{ device?.message || (device?.known ? '无状态说明' : '等待确认设备状态') }}
        </span>
      </span>
      <strong v-if="device?.requires_attention" class="biased" data-testid="device-attention">需人工关注</strong>
      <span v-if="device?.recovery_attempt" class="warning">恢复尝试 {{ device.recovery_attempt }}</span>
      <span class="grow"></span>
      <span v-if="scope.state?.restore.known && scope.state.restore.phase === 'applied'" class="restore-mini">恢复完成</span>
      <span>代次 <b class="mono" data-testid="device-generation">{{ device?.known ? device.generation : '—' }}</b></span>
      <span>测量 <b class="mono" data-testid="measurement-revision">{{ measurement?.known ? 'v' + measurement.revision : '未知' }}</b></span>
      <button class="inline-key" data-testid="open-status" :aria-pressed="desk.tool === 'status'" @click="openTool('status')">运行详情</button>
    </div>
  </header>
</template>
