<script setup lang="ts">
/**
 * 第一阶段单页控制台装配。
 * 启动只做只读 GET /api/state、GET /api/config，再建立同源 WS；不自动发送任何写请求。
 * 页面不存业务状态副本：权威状态在 scope.state，草稿在 deviceDraft / measurementDraft / rawConfig。
 */
import { computed, onBeforeUnmount, onMounted } from 'vue';
import StatusBar from './components/StatusBar.vue';
import DevicePanel from './components/DevicePanel.vue';
import WaveformCanvas from './components/WaveformCanvas.vue';
import MeasurementEditor from './components/MeasurementEditor.vue';
import ConfigActions from './components/ConfigActions.vue';
import { disposeStream, init, refreshState, reloadConfig, scope } from './store';

const accessState = computed(() => {
  const mock = scope.state?.mock;
  if (mock === true) {
    return {
      key: 'mock',
      label: '模拟模式',
      short: '仅使用模拟器',
      notice: '当前为模拟模式：显式应用只启动或重配模拟器，不会连接真实 ART 设备。',
      footer: '当前为模拟模式：本页不会连接真实 ART，也不会自动应用配置或启动真实输出。验收使用模拟器与临时隔离配置。真实反馈恢复与人工放行需在后续阶段按安全契约补齐。',
    };
  }
  if (mock === false) {
    return {
      key: 'hardware',
      label: '硬件模式',
      short: '会访问真实 ART',
      notice: '当前为硬件模式：点击“应用配置到设备”会连接并配置真实 ART 采集卡，可能中断当前采集；请先核对设备名、接线与触发条件。',
      footer: '当前为硬件模式：显式“应用配置到设备”会连接并配置真实 ART 设备，可能中断当前采集。本页不会自动应用配置或启动真实输出；真实反馈恢复与人工放行需在后续阶段按安全契约补齐。',
    };
  }
  return {
    key: 'unknown',
    label: '模式未知',
    short: '不假定不会访问真实 ART',
    notice: '尚未确认当前服务模式：读取到服务端状态前，请勿假定本页不会访问真实 ART 设备。',
    footer: '尚未确认当前服务是模拟模式还是硬件模式；在读取到服务端状态前，请勿假定本页不会访问真实 ART 设备。本页不会自动应用配置或启动真实输出；真实反馈恢复与人工放行需在后续阶段按安全契约补齐。',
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
  <div class="app-shell">
    <StatusBar />

    <main id="main" class="app-main" tabindex="-1">
      <section class="scope-banner" data-testid="scope-notice" aria-label="第一阶段范围说明">
        <div class="scope-banner-main">
          <span class="scope-kicker">第一阶段范围</span>
          <p>
            <strong class="scope-yes">可用：</strong>设备草稿与显式应用（{{ accessState.short }}）、最多 4 路原生 Canvas 波形、Mean 草稿与完整快照提交、配置草稿保存/回读。
            <strong class="scope-no">未启用：</strong>Ratio / 其它标量编辑、趋势、平台告警、反馈编辑与真实输出放行、通讯测试 / retry。界面不提供这些按钮，也不声称已实现。
          </p>
          <p
            class="scope-access-note"
            :class="`scope-access-${accessState.key}`"
            data-testid="mode-access-notice"
            :data-mode="accessState.key"
            role="status"
          >
            <strong>{{ accessState.label }}：</strong>{{ accessState.notice }}
          </p>
        </div>
        <p class="scope-banner-foot">
          关闭或刷新页面不会停止后端采集与测量；刷新/重连只恢复服务端实际状态，不重放旧命令。本阶段不启用真实输出，不用于现场闭环。
        </p>
      </section>

      <div class="alerts" aria-live="polite">
        <div v-if="!scope.bootDone" class="alert alert-info" data-testid="boot-loading" role="status">
          <span class="spinner" aria-hidden="true"></span>
          <div>正在读取服务状态与配置草稿（仅 <code>GET /api/state</code>、<code>GET /api/config</code>，不发送任何写请求）…</div>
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
      </div>

      <DevicePanel />
      <WaveformCanvas />
      <MeasurementEditor />
      <ConfigActions />

      <section class="panel scope-detail" data-testid="scope-detail" aria-labelledby="scope-detail-title">
        <header class="panel-head">
          <div class="panel-heading">
            <span class="section-index" aria-hidden="true">05</span>
            <div>
              <h2 id="scope-detail-title" class="panel-title">第一阶段能力边界 <span class="title-sub">已实现 vs 明确未启用</span></h2>
              <p class="panel-desc">只列出当前页面真实可操作的能力与已知缺口，不提供占位/虚假按钮；第二阶段及以后的功能不在此界面伪装可用。</p>
            </div>
          </div>
        </header>
        <div class="scope-columns">
          <div class="scope-col">
            <h3 class="group-title">本阶段可用 <span class="tiny">真实闭环</span></h3>
            <ul class="check-list">
              <li>查看服务实例、mock/真实模式、设备状态/代次/来源/配置版本、测量 revision、连接状态与设备 message。</li>
              <li>编辑完整设备草稿（7 个 art_params + 10 个 DeviceConfig 字段）并显式应用；channels_enabled 随 AI 通道同步；量程数组保留并按通道补齐。</li>
              <li>最多 4 路可见通道的原生 Canvas 波形；null 断线；按设备代次/来源过滤；显示来源、代次、帧号、点数、帧龄与颜色图例。</li>
              <li>Mean 草稿：新增、修改通道/起止时间/说明、删除、清空；提交完整 MeasurementSpec 快照（空数组可清空）；只读展示已生效 specs、读数与无效原因。</li>
              <li>配置草稿来源（user/default/missing）、保存与重新读取；保留 channels、未知字段、feedback_workers 语义；不自动应用。</li>
              <li>写回执严格区分已应用 / 已知未生效 / 结果未知；未知只重读状态，不自动重试；旧代次/旧 revision 的波形与读数不显示。</li>
            </ul>
          </div>
          <div class="scope-col scope-col-gap">
            <h3 class="group-title">明确未启用 <span class="tiny">第二阶段及以后 / 本阶段禁止</span></h3>
            <ul class="gap-list">
              <li><strong>反馈编辑与真实输出：</strong>不提供任务增删改、暂停/恢复、目标/PID 编辑或输出放行；feedback_workers 仅原样保留。</li>
              <li><strong>其它测量编辑：</strong>Ratio、Vpp、Vmax、Vmin 等不在本阶段编辑范围；已生效的非 Mean 项只读展示。</li>
              <li><strong>趋势与平台告警：</strong>不显示趋势图、历史曲线或弹窗式平台告警。</li>
              <li><strong>设备通讯测试 / 人工 retry：</strong>本页只有显式 apply，没有 test / retry 路由或按钮。</li>
              <li><strong>波形窗口交互：</strong>不提供缩放、拖动、窗口锁定/定位或通道配色编辑。</li>
              <li><strong>多用户 / 远程 / 配方 / 数据库：</strong>页面面向同源本机服务，不建设这些能力。</li>
            </ul>
          </div>
        </div>
        <p class="scope-detail-foot" data-testid="scope-access-foot">
          {{ accessState.footer }}
        </p>
      </section>
    </main>

    <footer class="app-footer">
      <span>ART 数字示波器 · Vue 3 第一阶段控制台</span>
      <span class="footer-sep" aria-hidden="true">·</span>
      <span>同源 <code>/api</code> 与 <code>ws(s)://&lt;当前主机&gt;/api/stream</code>，无外部 CDN / 字体 / 遥测</span>
      <span class="footer-sep" aria-hidden="true">·</span>
      <span>真实输出未启用</span>
    </footer>
  </div>
</template>
