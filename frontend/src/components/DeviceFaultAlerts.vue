<script setup lang="ts">
/**
 * 硬件故障非模态提醒（按 incident_id 去重）。
 *  - 只在权威 device.requires_attention=true 时存在；状态刷新/新帧不会重复追加同一 incident；
 *  - 新 incident_id 会追加新提醒；权威状态明确不再需要关注（或实例变化）时收起；
 *  - 不替代设备状态栏/设备页故障区，也不自动重启或重放命令；人工重试走 POST /api/device/retry {}。
 */
import { computed } from 'vue';
import { dismissFaultAlert, retryDevice, scope } from '../store';
import { formatClock } from '../format';

const alerts = computed(() => scope.faultAlerts);
const retryPending = computed(() => scope.deviceRetryFeedback.phase === 'pending');
const anyPending = computed(
  () =>
    scope.deviceFeedback.phase === 'pending' ||
    scope.deviceTestFeedback.phase === 'pending' ||
    retryPending.value,
);

function onRetry(): void {
  if (anyPending.value) return;
  void retryDevice();
}
</script>

<template>
  <div
    v-if="alerts.length"
    class="fault-alert-stack"
    data-testid="device-fault-alerts"
    :data-alert-count="alerts.length"
    aria-live="polite"
  >
    <div
      v-for="alert in alerts"
      :key="alert.key"
      class="fault-alert"
      data-testid="device-fault-alert"
      :data-incident-id="alert.incidentId"
      :data-recovery-attempt="alert.recoveryAttempt"
      :data-state="alert.state"
      role="status"
    >
      <div class="fault-alert-main">
        <span class="fault-mark" aria-hidden="true">!</span>
        <div class="fault-alert-text">
          <strong>新硬件故障事件：{{ alert.incidentId || '（未提供 incident_id，按 message 去重）' }}</strong>
          <span class="fault-alert-msg">{{ alert.message || '设备报告需要人工关注；请查看服务端硬件日志。' }}</span>
          <span class="tiny">
            首次提示时间 {{ formatClock(alert.firstSeenAt) }} · 已提示 1 次（同一 incident_id 不重复弹/不刷屏；新故障可再次提示）。
            日志提示：请查看服务端硬件 journal / 日志与接线后再人工重试；核心最多自动重连一次，恢复后真实输出仍需人工放行。
            <template v-if="alert.recoveryAttempt"> 本次已尝试恢复 {{ alert.recoveryAttempt }} 次。</template>
          </span>
        </div>
      </div>
      <div class="fault-alert-actions">
        <button
          type="button"
          class="btn btn-warning btn-sm"
          data-testid="device-fault-alert-retry"
          :disabled="anyPending"
          title="POST /api/device/retry {}：使用最近已生效配置重试连接（不读取页面草稿）"
          @click="onRetry"
        >
          <span v-if="retryPending" class="spinner" aria-hidden="true"></span>
          {{ retryPending ? '正在重试…' : '人工重试连接（最近生效配置）' }}
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          data-testid="device-fault-alert-dismiss"
          title="关闭此条故障提醒（权威设备状态仍显示在状态栏；故障未恢复时设备页故障区仍存在）"
          @click="dismissFaultAlert(alert.key)"
        >
          关闭提醒
        </button>
      </div>
    </div>
  </div>
</template>
