<script setup lang="ts">
import { computed } from 'vue';
import { dismissPlateauAlert, scope, type PlateauAlert } from '../store';
import { formatNumber } from '../format';
import { showPage } from '../workspace';
const plateauAlerts = computed(() => scope.plateauAlerts);
function alertWindowText(alert: PlateauAlert): string {
  const start = alert.startMs !== null ? `${formatNumber(alert.startMs, 3)} ms` : '—';
  const end = alert.endMs !== null ? `${formatNumber(alert.endMs, 3)} ms` : '—';
  return `${start} – ${end}`;
}
</script>
<template>
    <!-- 平台告警（非模态；30s 同 tag 去重；只属于当前 generation+revision；不暂停/不清值） -->
    <div
      v-if="plateauAlerts.length"
      class="plateau-alert-region"
      data-testid="plateau-alerts"
      role="status"
      aria-live="polite"
      :data-count="plateauAlerts.length"
    >
      <div class="plateau-head">
        <span class="plateau-icon" aria-hidden="true">△</span>
        <strong>测量平台波动超限 · {{ plateauAlerts.length }}</strong>
        <span class="tiny">同一测量 30 秒内仅提醒一次</span>
      </div>
      <ul class="plateau-list">
        <li
          v-for="alert in plateauAlerts"
          :key="`${alert.tag}-${alert.at}`"
          class="plateau-alert"
          data-testid="plateau-alert"
          :data-tag="alert.tag"
          :data-generation="alert.generation"
          :data-revision="alert.revision"
          :data-mean="alert.mean ?? ''"
          :data-vpp="alert.vpp ?? ''"
          :data-limit="alert.limit ?? ''"
          :data-start-ms="alert.startMs ?? ''"
          :data-end-ms="alert.endMs ?? ''"
          :data-sequence="alert.sequenceNum"
        >
          <div class="plateau-body">
            <div class="plateau-line">
              <button type="button" class="inline-key mono" :data-testid="'plateau-locate-' + alert.tag"
                title="定位到当前生效窗口" @click="showPage('scope', true, alert.tag)">{{ alert.tag }} ↗</button>
              <span>均值 {{ formatNumber(alert.mean, 5) }} V</span>
              <span>Vpp {{ formatNumber(alert.vpp, 5) }} V</span>
              <span>limit {{ formatNumber(alert.limit, 5) }} V</span>
              <span>窗口 {{ alertWindowText(alert) }}</span>
              <span>样本数 {{ alert.sampleCount ?? '—' }}</span>
            </div>
            <div class="plateau-note">
              <strong>请核对窗口位置。此提示不会自动暂停 worker。</strong>
              代次 {{ alert.generation }} · 测量 v{{ alert.revision }} · 帧 #{{ alert.sequenceNum }}
            </div>
          </div>
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            :data-testid="`plateau-alert-dismiss-${alert.tag}`"
            title="关闭此条平台告警（不会暂停反馈或清除测量值）"
            @click="dismissPlateauAlert(alert.tag)"
          >
            知道了
          </button>
        </li>
      </ul>
    </div>
</template>
