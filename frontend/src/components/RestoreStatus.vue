<script setup lang="ts">
/**
 * 配置恢复状态（只读展示 state.restore）。
 *  - 启动恢复由后端自动执行（仅 measurements + feedback_workers，不应用 device、不自动放行真实输出）；
 *  - applying_* 时 store 以 250ms 有限轮询 GET /api/state 直到终态/上限，本组件展示等待与耗尽提示；
 *  - 失败/取消/未知明确展示；不因本提示推断设备已应用或输出已放行。
 */
import { computed } from 'vue';
import { RESTORE_POLL_MAX_ATTEMPTS, RESTORE_POLL_MS, refreshRestoreState, scope } from '../store';
import { errorMessage, formatClock, type Tone } from '../format';

const restore = computed(() => scope.state?.restore ?? null);
const phase = computed(() => {
  if (!restore.value || !restore.value.known) return 'unknown';
  return restore.value.phase || 'idle';
});
const applying = computed(
  () => phase.value === 'applying_measurements' || phase.value === 'applying_feedback',
);
const sourceLabelText = computed(() => {
  switch (restore.value?.source) {
    case 'startup':
      return '启动自动恢复';
    case 'web':
      return '页面显式恢复';
    case 'none':
      return '无（未触发）';
    default:
      return restore.value?.source || '未知';
  }
});

const status = computed<{ text: string; tone: Tone; icon: string }>(() => {
  if (!restore.value || !restore.value.known) {
    return { text: '恢复状态未知', tone: 'unknown', icon: '?' };
  }
  switch (phase.value) {
    case 'idle':
      return { text: '尚未进行配置恢复', tone: 'idle', icon: '·' };
    case 'applying_measurements':
      return { text: '正在恢复测量配置', tone: 'info', icon: '…' };
    case 'applying_feedback':
      return { text: '测量已提交，正在投递反馈批次', tone: 'info', icon: '…' };
    case 'applied':
      return { text: '配置恢复完成', tone: 'ok', icon: '✓' };
    case 'failed':
      return { text: '配置恢复失败', tone: 'danger', icon: '!' };
    case 'cancelled':
      return { text: '配置恢复已取消', tone: 'warn', icon: '×' };
    default:
      return { text: `恢复状态 · ${phase.value}`, tone: 'unknown', icon: '?' };
  }
});

const showBanner = computed(() => {
  // idle 且无历史恢复时不占大面积，只在配置面板/顶部保留紧凑行；其余阶段始终展示。
  return phase.value !== 'idle';
});

async function onRefreshRestore(): Promise<void> {
  if (scope.stateRefreshing) return;
  await refreshRestoreState();
}

const refreshedText = computed(() => `状态读取于 ${formatClock(scope.stateLoadedAt)} · 页面轮询 ${RESTORE_POLL_MS} ms/次、最多 ${RESTORE_POLL_MAX_ATTEMPTS} 次（约 ${Math.round((RESTORE_POLL_MS * RESTORE_POLL_MAX_ATTEMPTS) / 1000)} 秒），终态即停`);
</script>

<template>
  <section
    v-if="scope.bootDone && scope.state"
    class="restore-status"
    :class="[`restore-${status.tone}`, { 'is-compact': !showBanner }]"
    data-testid="restore-status"
    :data-phase="phase"
    :data-source="restore?.source || 'unknown'"
    :data-restore-id="restore?.restore_id ?? ''"
    :data-outcome="restore?.outcome || ''"
    :data-measurement-revision="restore?.measurement_revision ?? ''"
    :data-known="restore?.known ? 'true' : 'false'"
    :data-polling="scope.restorePollActive ? 'true' : 'false'"
    :role="status.tone === 'danger' ? 'alert' : 'status'"
    :aria-live="status.tone === 'danger' ? 'assertive' : 'polite'"
  >
    <div class="restore-line">
      <span class="restore-icon" :class="`tone-${status.tone}`" aria-hidden="true">{{ status.icon }}</span>
      <strong class="restore-title" data-testid="restore-title">{{ status.text }}</strong>
      <span class="badge badge-muted" data-testid="restore-source">来源：{{ sourceLabelText }}</span>
      <span class="tiny mono" data-testid="restore-meta">
        <template v-if="restore?.known">
          恢复 #{{ restore.restore_id }}
          <template v-if="restore.outcome"> · {{ restore.outcome }}</template>
          <template v-if="restore.measurement_revision !== null && restore.measurement_revision !== undefined">
            · 测量 v{{ restore.measurement_revision }}
          </template>
        </template>
      </span>
      <span class="toolbar-spacer"></span>
      <button
        type="button"
        class="key"
        data-testid="restore-refresh"
        :disabled="scope.stateRefreshing"
        title="只读 GET /api/state，重新读取恢复状态；不发送任何写请求、不自动重试恢复"
        @click="onRefreshRestore"
      >
        <span v-if="scope.stateRefreshing" class="spinner" aria-hidden="true"></span>
        {{ scope.stateRefreshing ? '读取中…' : '刷新恢复状态' }}
      </button>
    </div>

    <div v-if="showBanner || scope.restorePollExhausted" class="restore-body">
      <p class="restore-message" data-testid="restore-message">
        <template v-if="!restore || !restore.known">
          服务端没有提供可识别的 state.restore；不推断恢复已完成或失败。请刷新状态或检查服务端版本。
        </template>
        <template v-else-if="restore.message">{{ restore.message }}</template>
        <template v-else-if="phase === 'idle'">当前没有进行中的恢复；设备配置不会被恢复流程自动应用。</template>
        <template v-else-if="applying">正在等待恢复终态（有限轮询 GET /api/state）…</template>
        <template v-else>服务端未提供进一步说明。</template>
      </p>
      <p v-if="applying && !scope.restorePollExhausted" class="tiny restore-note" data-testid="restore-polling-note">
        正在等待服务端的恢复结果（已轮询 {{ scope.restorePollAttempts }}/{{ RESTORE_POLL_MAX_ATTEMPTS }} 次）；{{ refreshedText }}。恢复仅恢复测量与反馈，不会应用设备配置或自动放行真实输出。
      </p>
      <div v-if="scope.restorePollExhausted" class="restore-exhausted" data-testid="restore-poll-exhausted" role="status">
        轮询已达上限（{{ RESTORE_POLL_MAX_ATTEMPTS }} 次）但服务端仍报告 {{ phase }}；已停止高频轮询，不视为完成。可点击“刷新恢复状态”重新读取 state，或检查服务端日志。
      </div>
      <p v-if="phase === 'applied'" class="tiny restore-note" data-testid="restore-applied-note">
        本次恢复中<strong>设备配置未被应用</strong>，真实输出<strong>未被自动放行</strong>。真实目标需人工放行。
      </p>
      <p v-else-if="phase === 'failed'" class="tiny restore-note" data-testid="restore-failed-note">
        未自动重试。已生效的测量和反馈状态请分别在设置页核对。
      </p>
      <p v-else-if="phase === 'cancelled'" class="tiny restore-note" data-testid="restore-cancelled-note">
        旧反馈批次未投递，未自动重试。
      </p>
      <details v-if="scope.restorePollExhausted" class="tiny">
        <summary>查看读取错误信息</summary>
        <span>{{ scope.stateError ? errorMessage(scope.stateError) : '（无额外错误信息）' }}</span>
      </details>
    </div>
  </section>
</template>
