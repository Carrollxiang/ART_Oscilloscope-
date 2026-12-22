<script setup lang="ts">
/**
 * 配置动作面板：保存/回读完整配置草稿。
 * 保存只写用户配置文件（不应用到设备/测量/反馈）；重新读取只回填草稿。
 * 明确保留 channels、未知字段与 feedback_workers 既有语义；不提供反馈编辑/真实输出操作。
 */
import { computed } from 'vue';
import {
  deviceValidation,
  measurementValidation,
  reloadConfig,
  saveConfig,
  scope,
} from '../store';
import { configSourceLabel, feedbackSourceLabel, formatDateTime } from '../format';

const feedback = computed(() => scope.configFeedback);
const pending = computed(() => feedback.value.phase === 'pending');

const sourceRaw = computed(() => {
  if (!scope.configLoadedOnce || !scope.rawConfig) return scope.configLoading ? 'loading' : 'unread';
  return scope.configSource || 'unknown';
});
const sourceText = computed(() => {
  if (sourceRaw.value === 'loading') return '读取中…';
  if (sourceRaw.value === 'unread') return '尚未读取';
  return `${configSourceLabel(sourceRaw.value)}（${sourceRaw.value}）`;
});

const feedbackSourceText = computed(() => {
  if (!scope.configLoadedOnce || !scope.rawConfig) return '—';
  const raw = scope.feedbackSource || 'unknown';
  return `${feedbackSourceLabel(raw)}（${raw}）`;
});

const topLevelKeys = computed<string[]>(() =>
  scope.rawConfig ? Object.keys(scope.rawConfig) : [],
);

const channelsCount = computed<number | null>(() => {
  const channels = scope.rawConfig?.channels;
  return Array.isArray(channels) ? channels.length : null;
});

const hasFeedbackKey = computed(
  () => scope.rawConfig !== null && Object.prototype.hasOwnProperty.call(scope.rawConfig, 'feedback_workers'),
);
const feedbackRaw = computed(() => scope.rawConfig?.feedback_workers);
const feedbackKind = computed<'missing' | 'empty' | 'tasks' | 'unknown'>(() => {
  if (!hasFeedbackKey.value) return 'missing';
  if (Array.isArray(feedbackRaw.value)) return feedbackRaw.value.length === 0 ? 'empty' : 'tasks';
  return 'unknown';
});
const feedbackCount = computed(() => (Array.isArray(feedbackRaw.value) ? feedbackRaw.value.length : 0));
const feedbackConfigText = computed(() => {
  switch (feedbackKind.value) {
    case 'missing':
      return '配置中缺少 feedback_workers：保存时保持缺失，不凭空创建任务。';
    case 'empty':
      return 'feedback_workers 显式 []：保存时原样保留为空列表。';
    case 'tasks':
      return `feedback_workers 含 ${feedbackCount.value} 个任务：保存时原样保留；第一阶段不自动恢复、不提供操作。`;
    default:
      return 'feedback_workers 不是数组（未识别）：保存时原样保留，不做转换。';
  }
});

const otherKeys = computed(() =>
  topLevelKeys.value.filter((key) => !['channels', 'device', 'measurements', 'feedback_workers'].includes(key)),
);

const draftsInvalid = computed(() => {
  const errors: string[] = [];
  if (!deviceValidation.value.ok) errors.push(`设备草稿 ${deviceValidation.value.errors.length} 项错误`);
  if (!measurementValidation.value.ok) errors.push(`测量草稿 ${measurementValidation.value.errors.length} 项错误`);
  return errors;
});

const saveHint = computed(() => {
  if (!scope.draftsReady) return '草稿正在读取初始化…';
  if (pending.value) return '上一次保存仍在等待回执…';
  if (scope.configLoading) return '正在读取配置…';
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    return '尚未成功读取配置：为避免覆盖未知的现有配置，请先成功“重新读取配置”后再保存。';
  }
  if (draftsInvalid.value.length > 0) {
    return `草稿校验未通过（${draftsInvalid.value.join('、')}），请先修正后再保存。`;
  }
  return '';
});
const canSave = computed(() => saveHint.value === '');
const canReload = computed(() => !scope.configLoading && !pending.value);

const phaseLabel = computed(() => {
  switch (feedback.value.phase) {
    case 'pending':
      return '正在保存';
    case 'saved':
      return '草稿已保存';
    case 'reloaded':
      return '已重新读取';
    case 'failed':
      return '失败';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

async function onSave(): Promise<void> {
  if (!canSave.value) return;
  await saveConfig();
}

async function onReload(): Promise<void> {
  if (!canReload.value) return;
  await reloadConfig();
}
</script>

<template>
  <section class="panel" data-testid="config-panel" aria-labelledby="config-title">
    <header class="panel-head">
      <div class="panel-heading">
        <span class="section-index" aria-hidden="true">04</span>
        <div>
          <h2 id="config-title" class="panel-title">配置草稿保存与回读 <span class="title-sub">仅草稿，不自动应用</span></h2>
          <p class="panel-desc">
            保存只把当前设备/测量草稿写入用户配置文件（<code>PUT /api/config</code>），不应用到设备、测量或反馈；“重新读取”只回填草稿。读取配置永远不触发采集或真实输出。
          </p>
        </div>
      </div>
      <div class="panel-badges">
        <span class="badge badge-muted" data-testid="config-top-keys">{{ topLevelKeys.length ? `保留字段 ${topLevelKeys.length} 个` : '尚无配置文档' }}</span>
      </div>
    </header>

    <div class="config-info" data-testid="config-draft-summary">
      <div class="info-grid">
        <div class="info-item">
          <span class="info-key">配置来源</span>
          <span
            class="info-val"
            data-testid="config-source"
            :data-source="sourceRaw"
          >
            <span
              class="source-pill"
              :class="{
                'source-user': sourceRaw === 'user',
                'source-default': sourceRaw === 'default',
                'source-missing': sourceRaw === 'missing' || sourceRaw === 'unread',
                'source-loading': sourceRaw === 'loading',
              }"
            >{{ sourceRaw === 'loading' ? '读取中' : sourceRaw === 'unread' ? 'UNREAD' : sourceRaw.toUpperCase() }}</span>
            {{ sourceText }}
          </span>
        </div>
        <div class="info-item">
          <span class="info-key">反馈段来源</span>
          <span class="info-val" data-testid="config-feedback-source">{{ feedbackSourceText }}</span>
        </div>
        <div class="info-item">
          <span class="info-key">最近读取</span>
          <span class="info-val mono" data-testid="config-loaded-at">{{ formatDateTime(scope.configLoadedAt) }}</span>
        </div>
        <div class="info-item">
          <span class="info-key">channels</span>
          <span class="info-val" data-testid="config-channels">
            {{ channelsCount !== null ? `${channelsCount} 项（原样保留，不编辑）` : '未包含 channels（保持缺失，不创建）' }}
          </span>
        </div>
        <div class="info-item">
          <span class="info-key">feedback_workers</span>
          <span class="info-val" data-testid="config-feedback-workers">{{ feedbackConfigText }}</span>
        </div>
        <div class="info-item">
          <span class="info-key">其它顶层字段</span>
          <span class="info-val mono" data-testid="config-extra-keys">
            {{ otherKeys.length ? otherKeys.join('、') : '无（未知字段会原样保留）' }}
          </span>
        </div>
        <div class="info-item info-item-wide">
          <span class="info-key">已读取的顶层键</span>
          <span class="info-val mono" data-testid="config-top-keys-list">
            {{ topLevelKeys.length ? topLevelKeys.join('、') : '—（尚未成功读取配置）' }}
          </span>
        </div>
      </div>

      <div v-if="sourceRaw === 'missing'" class="warn-box" data-testid="config-missing-notice">
        <strong>未找到用户配置与项目默认配置：</strong>当前显示内置初始草稿，未自动保存。点击“保存配置草稿”将创建用户配置（仅保存草稿，不自动应用）。
      </div>
      <div v-else-if="sourceRaw === 'unread' && !scope.configLoading" class="warn-box" data-testid="config-unread-notice">
        尚未成功读取配置文档：当前为内置初始草稿。请点击“重新读取配置”；在成功读取之前，保存按钮保持禁用，避免覆盖未知的现有配置。
      </div>

      <ul class="preserve-list">
        <li><strong>device</strong> 草稿按旧格式写回 <code>{ params, config, duration }</code>，完整 7 + 10 字段；params/config 内未知字段原样保留。</li>
        <li><strong>measurements</strong> 草稿保留显示字段 <code>name</code> / <code>channel_name</code> 与未知字段；运行时提交会剥离这些字段，仅发送 MeasurementSpec。</li>
        <li><strong>channels</strong>、顶层未知字段、未编辑内容均原样保留。</li>
        <li><strong>feedback_workers</strong> 显式 <code>[]</code> 保留为空；缺失时保持缺失，不会凭空创建任务；本阶段不自动恢复反馈。</li>
      </ul>
    </div>

    <div class="action-row">
      <button
        type="button"
        class="btn btn-primary"
        data-testid="config-save"
        :disabled="!canSave"
        :title="saveHint || '保存完整配置草稿到用户配置文件（不应用到设备/测量/反馈）'"
        @click="onSave"
      >
        <span v-if="pending" class="spinner" aria-hidden="true"></span>
        {{ pending ? '正在保存草稿…' : '保存配置草稿' }}
      </button>
      <button
        type="button"
        class="btn btn-secondary"
        data-testid="config-reload"
        :disabled="!canReload"
        title="GET /api/config 并覆盖设备/测量草稿；不会自动应用到设备、测量或反馈"
        @click="onReload"
      >
        <span v-if="scope.configLoading" class="spinner" aria-hidden="true"></span>
        {{ scope.configLoading ? '正在读取…' : '重新读取配置' }}
      </button>
      <span class="action-hint">
        保存与读取只作用于配置草稿；<strong>保存成功 ≠ 已生效</strong>，需另行显式应用设备/提交测量。
      </span>
    </div>
    <p v-if="saveHint" class="field-hint" data-testid="config-save-hint">
      “保存配置草稿”当前不可用：{{ saveHint }}
    </p>
    <p v-else class="field-hint" data-testid="config-save-hint">
      “重新读取配置”会用已保存文档覆盖设备/测量草稿（包括未保存编辑）；这是显式的回填动作，不会触发任何写请求或应用。
    </p>

    <div
      class="result-box"
      :class="`result-${feedback.phase}`"
      data-testid="config-status"
      :data-phase="feedback.phase"
      role="status"
      aria-live="polite"
    >
      <template v-if="feedback.phase === 'idle'">
        <span class="result-idle">
          尚未执行保存或重新读取操作。启动时的 GET /api/config 只回填草稿，不写文件、不应用配置。
        </span>
      </template>
      <template v-else>
        <div class="result-head">
          <span class="result-badge">{{ phaseLabel }}</span>
          <span v-if="feedback.phase === 'pending'" class="result-meta mono" data-testid="config-pending-request">
            请求 #{{ feedback.localRequestId }} · 等待保存回执…
          </span>
          <span v-else class="result-meta mono">
            <template v-if="feedback.source">来源 {{ feedback.source }}</template>
            <template v-if="feedback.errorCode"> · {{ feedback.errorCode }}</template>
            <template v-if="feedback.httpStatus !== null"> · HTTP {{ feedback.httpStatus }}</template>
          </span>
        </div>
        <p class="result-message">{{ feedback.message }}</p>
        <p v-if="feedback.phase === 'pending'" class="result-note">
          正在等待服务端确认写入；不重复发送，也不会自动重试写请求。
        </p>
        <p v-if="feedback.phase === 'saved'" class="result-note">
          提示：仅表示草稿写入用户配置成功，<strong>未应用到设备、测量或反馈</strong>。可点击“重新读取配置”核对已保存内容。
        </p>
        <p v-if="feedback.phase === 'reloaded'" class="result-note">
          已用已保存配置回填设备/测量草稿；未发送任何写请求，也未改变当前已生效的设备或测量版本。
        </p>
        <p v-if="feedback.phase === 'unknown'" class="result-note">
          未自动重试保存。已尝试只读回查；当前草稿保留，请确认 <code>config-source</code> 与内容后决定是否再次显式保存。
        </p>
        <p v-if="feedback.phase === 'failed'" class="result-note">
          未自动重试保存；当前草稿与已存储内容保持原样（若为校验错误则需先修正草稿）。
        </p>
      </template>
    </div>

    <div class="gap-notice" data-testid="feedback-gap-notice">
      <div class="gap-head">
        <span class="gap-icon" aria-hidden="true">i</span>
        <strong>反馈编辑 / 真实输出：不在第一阶段，未启用。</strong>
      </div>
      <p>
        本页不提供反馈任务的新增、编辑、暂停、恢复、删除或真实输出放行；配置中的 <code>feedback_workers</code> 只作为草稿原样保留/回读，不自动恢复，也不会令真实输出生效。模拟采集与硬件替身验证均不授予真实输出许可。
      </p>
    </div>
  </section>
</template>
