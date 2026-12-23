<script setup lang="ts">
/**
 * 第二阶段单页控制台装配。
 * 启动只做只读 GET /api/state、GET /api/config、GET /api/feedback，再建立同源 WS；不自动发送任何写请求。
 * 页面不存业务状态副本：权威状态在 scope.state，草稿在 deviceDraft / measurementDraft / rawConfig；
 * 启动恢复由后端执行（只恢复测量+反馈，不应用 device、不自动放行真实输出），前端展示 state.restore。
 */
import { computed, onBeforeUnmount, onMounted } from 'vue';
import StatusBar from './components/StatusBar.vue';
import DeviceFaultAlerts from './components/DeviceFaultAlerts.vue';
import RestoreStatus from './components/RestoreStatus.vue';
import DevicePanel from './components/DevicePanel.vue';
import DiagnosticDesk from './components/DiagnosticDesk.vue';
import FeedbackBoard from './components/FeedbackBoard.vue';
import PlateauAlerts from './components/PlateauAlerts.vue';
import { desk, openTool, pageTitles, showPage, toolTitles } from './workspace';
import RunDetails from './components/RunDetails.vue';
import MeasurementEditor from './components/MeasurementEditor.vue';
import TrendCanvas from './components/TrendCanvas.vue';
import FeedbackPanel from './components/FeedbackPanel.vue';
import ConfigActions from './components/ConfigActions.vue';
import { disposeStream, init, refreshState, reloadConfig, scope } from './store';

const accessState = computed(() => {
  const mock = scope.state?.mock;
  if (mock === true) {
    return {
      key: 'mock',
      label: '模拟模式',
      short: '仅使用模拟器',
      notice: '当前为模拟模式。应用仅启动或重配模拟器，不会连接真实 ART，通讯测试和重试会被拒绝。',
      footer: '当前为模拟模式，服务端禁止真实输出。恢复配置或修改真实目标后，任务需人工放行。',
    };
  }
  if (mock === false) {
    return {
      key: 'hardware',
      label: '硬件模式',
      short: '会访问真实 ART',
      notice: '当前为硬件模式。应用设备配置会连接并配置真实 ART，可能中断当前采集。测试硬件通讯只测试草稿，重试连接使用最近生效配置。',
      footer: '当前为硬件模式。三种操作均会访问真实 ART，测试不应用、重试不读草稿。新建真实目标可能直接输出。恢复或修改真实目标后需人工放行。',
    };
  }
  return {
    key: 'unknown',
    label: '模式未知',
    short: '不假定不会访问真实 ART',
    notice: '尚未确认当前服务模式。请勿假定本页不会访问真实 ART 或真实输出目标。',
    footer: '请勿假定本页不会访问真实 ART，操作前须核对设备与反馈目标。',
  };
});

onMounted(() => {
  void init();
});

onBeforeUnmount(() => {
  disposeStream();
});
</script>

<template>
  <a class="skip-link" href="#main">跳到主要内容</a>
  <div class="instrument" :class="{ graphite: desk.dark }">
    <StatusBar />
    <main id="main" class="work-surface" :class="{ 'tools-on': desk.tool }" tabindex="-1">
      <div class="alerts" aria-live="polite">
        <div v-if="!scope.bootDone" class="alert alert-info" data-testid="boot-loading" role="status">
          <span class="spinner" aria-hidden="true"></span>
          <div>正在读取服务状态、配置草稿与反馈参数…</div>
        </div>
        <div v-if="scope.stateError" class="alert alert-danger" data-testid="state-error" role="alert">
          <div><strong>状态读取异常：</strong>{{ scope.stateError }}</div>
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            data-testid="state-retry"
            :disabled="scope.stateRefreshing"
            @click="refreshState()"
          >
            {{ scope.stateRefreshing ? '读取中…' : '重试读取状态' }}
          </button>
        </div>
        <div v-if="scope.configError" class="alert alert-danger" data-testid="config-error" role="alert">
          <div><strong>配置读取异常：</strong>{{ scope.configError }}</div>
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            data-testid="config-retry"
            :disabled="scope.configLoading"
            @click="reloadConfig()"
          >
            {{ scope.configLoading ? '读取中…' : '重试读取配置' }}
          </button>
        </div>
        <div v-if="scope.bootDone && !scope.hasSessionCookie" class="alert alert-warn" data-testid="session-warning" role="alert">
          <div>
            <strong>未检测到本地会话 cookie（<code>scope_session</code>）：</strong>写操作可能被服务端拒绝。请通过服务根地址 <code>/</code> 打开本页并刷新以获取可读 cookie；所有写请求会自动携带 <code>X-Scope-Token</code>。
          </div>
        </div>
        <div v-if="scope.bootDone && scope.state?.running === false" class="alert alert-warn" data-testid="service-stopped-notice" role="status">
          <div><strong>服务报告已停止：</strong>页面不会自动重启服务或应用配置；请按后端进程的启动/退出说明处理。</div>
        </div>
        <RestoreStatus v-show="desk.tool === 'status' || desk.tool === 'config' || !['idle','applied'].includes(scope.state?.restore.phase ?? 'idle')" />
        <DeviceFaultAlerts />
        <PlateauAlerts />
      </div>

      <div v-if="desk.tool" class="tool-rail">
        <button class="key" data-testid="tool-back" @click="showPage(desk.page)">← 返回{{ pageTitles[desk.page] }}</button>
        <strong>{{ toolTitles[desk.tool] }}</strong>
        <span class="grow"></span>
        <template v-if="desk.tool === 'measurements'">
          <span>解锁后拖动窗口会提交完整测量草稿</span>
          <button class="inline-key" @click="openTool('trends')">{{ toolTitles.trends }} ↗</button>
        </template>
        <button v-else-if="desk.tool === 'trends'" class="inline-key" @click="openTool('measurements')">{{ toolTitles.measurements }} ↗</button>
        <span v-else-if="desk.tool === 'feedback'">参数直接提交到运行中的服务，配置文件保持不变</span>
        <span v-else-if="desk.tool === 'config'">保存只写入文件，恢复仅应用测量与反馈</span>
      </div>

      <FeedbackBoard v-if="desk.page === 'watch' && !desk.tool" />
      <div :class="desk.tool === 'measurements' ? 'tools-grid measure-workspace' : 'diagnosis-wrap'">
        <DiagnosticDesk v-show="desk.tool === 'measurements' || (desk.page === 'scope' && !desk.tool)" />
        <MeasurementEditor v-show="desk.tool === 'measurements'" />
      </div>
      <section v-show="desk.tool === 'status' || desk.tool === 'device'" class="access-notice" data-testid="scope-notice" :data-mode="accessState.key">
        <strong>{{ accessState.short }}</strong>
        <span data-testid="mode-access-notice" :data-mode="accessState.key" role="status">{{ accessState.notice }}</span>
        <span v-show="desk.tool === 'status'" data-testid="scope-access-foot">真实输出 · {{ accessState.footer }}</span>
      </section>
      <RunDetails v-show="desk.tool === 'status'" />
      <DevicePanel v-show="desk.tool === 'device'" />
      <TrendCanvas v-show="desk.tool === 'trends'" />
      <FeedbackPanel v-show="desk.tool === 'feedback'" />
      <ConfigActions v-show="desk.tool === 'config'" />
    </main>
  </div>
</template>
