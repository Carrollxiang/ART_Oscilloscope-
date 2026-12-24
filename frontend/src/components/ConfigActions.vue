<script setup lang="ts">
/**
 * 配置动作面板：另存为导出/回读完整配置草稿。
 * 另存为经浏览器“另存为”对话框写用户选择的文件：不写服务默认用户配置、不应用到设备/测量/反馈；重新读取只回填草稿。
 * 明确保留 channels、未知字段与 feedback_workers 既有语义；不提供反馈编辑/真实输出操作。
 */
import { computed } from 'vue';
import { asRecord } from '../drafts';
import { openTool } from '../workspace';
import {
  configImportBlockedReason,
  deviceValidation,
  importConfigFile,
  measurementValidation,
  reloadConfig,
  restoreDraftMeasurementsAndFeedback,
  saveConfig,
  scope,
} from '../store';
import { configSourceLabel, feedbackSourceLabel, formatDateTime } from '../format';

const feedback = computed(() => scope.configFeedback);
const pending = computed(() => feedback.value.phase === 'pending');
const restore = computed(() => scope.restoreFeedback);
const restorePending = computed(() => restore.value.phase === 'pending');

const sourceRaw = computed(() => {
  if (!scope.configLoadedOnce || !scope.rawConfig) return scope.configLoading ? 'loading' : 'unread';
  return scope.configSource || 'unknown';
});
const sourceText = computed(() => {
  if (sourceRaw.value === 'loading') return '读取中…';
  if (sourceRaw.value === 'unread') return '尚未读取';
  return configSourceLabel(sourceRaw.value);
});

const feedbackSourceText = computed(() => {
  if (!scope.configLoadedOnce || !scope.rawConfig) return '—';
  const raw = scope.feedbackSource || 'unknown';
  return feedbackSourceLabel(raw);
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
      return '文件未提供反馈列表；另存为时若读取到当前运行任务会写入该段，读取失败时保持缺失。';
    case 'empty':
      return '文件为显式 []；另存为时改用当前运行任务，读取失败时原样保留 []。';
    case 'tasks':
      return '文件含 ' + feedbackCount.value + ' 个任务；另存为时改用当前运行任务。';
    default:
      return 'feedback_workers 不是数组（未识别）：另存时原样保留，不做转换。';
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
  if (pending.value) return '上一次另存为仍在等待回执…';
  if (scope.configLoading) return '正在读取配置…';
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    return '尚未成功读取配置：另存为以已读取的配置文档为基底，请先成功“重新读取配置”。';
  }
  if (draftsInvalid.value.length > 0) {
    return `草稿校验未通过（${draftsInvalid.value.join('、')}），请先修正后再另存为。`;
  }
  return '';
});
const canSave = computed(() => saveHint.value === '');
const canReload = computed(() => !scope.configLoading && !pending.value);

const restoreHint = computed(() => {
  if (!scope.draftsReady) return '草稿正在读取初始化…';
  if (restorePending.value) return '上一次“应用当前草稿的测量与反馈”仍在等待回执…';
  if (scope.configLoading) return '正在读取配置…';
  if (pending.value) return '另存为仍在等待回执…';
  if (scope.measurementFeedback.phase === 'pending') return '测量提交仍在等待回执…';
  if (scope.feedbackCommand.phase === 'pending') return '反馈命令仍在等待回执…';
  if (!scope.configLoadedOnce || scope.rawConfig === null) {
    return '尚未成功读取配置，无法构造当前完整配置文档；请先“重新读取配置”。';
  }
  if (!measurementValidation.value.ok) {
    return `测量草稿校验未通过（${measurementValidation.value.errors.length} 项错误），请先修正。`;
  }
  if (!deviceValidation.value.ok) {
    return `设备草稿校验未通过（${deviceValidation.value.errors.length} 项错误）；完整配置文档需要有效 device 草稿（恢复不会应用它）。`;
  }
  return '';
});
const canRestore = computed(() => restoreHint.value === '');

const restoreOutcomeLabel = computed(() => {
  switch (restore.value.phase) {
    case 'pending':
      return '等待恢复回执';
    case 'applied':
      return '恢复完成';
    case 'partial':
      return '测量已生效 · 反馈未恢复';
    case 'failed':
      return '恢复未生效';
    case 'cancelled':
      return '恢复已取消';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});

function restoreMeasurementText(): string {
  const r = restore.value;
  if (r.phase === 'idle') return '—';
  if (r.phase === 'pending') return '等待测量草稿提交与反馈恢复结果…';
  if (r.phase === 'applied' || r.phase === 'partial') {
    const rev = r.measurementRevision !== null ? `v${r.measurementRevision}` : '测量已按回执生效';
    return `测量草稿：已生效（${rev}）`;
  }
  if (r.phase === 'cancelled') return '测量草稿：未确认生效（恢复已取消，旧批次未投递）';
  if (r.phase === 'failed') return '测量草稿：未生效（见下方说明）';
  return '测量草稿：结果未知，已重读 state';
}

function restoreFeedbackText(): string {
  const r = restore.value;
  if (r.phase === 'idle') return '—';
  if (r.phase === 'pending') return '等待反馈批次结果（仅在测量 applied 后投递）…';
  if (r.phase === 'applied') {
    if (r.feedbackOk === null) return '未投递反馈批次，既有任务保留。';
    if (r.feedbackOk === false) return '反馈任务：回执为失败（以 state.restore 与反馈列表为准）';
    return '反馈任务已按当前配置恢复。真实目标需人工放行。';
  }
  if (r.phase === 'partial') return '反馈任务：未恢复（既有反馈任务保留，未投递旧批次）';
  if (r.phase === 'cancelled') return '反馈任务：未投递（恢复已取消）';
  if (r.phase === 'failed') return '反馈任务：未恢复/未投递（以 state.restore 与反馈列表为准）';
  return '反馈任务：结果未知，请检查 state.restore 与 GET /api/feedback';
}

const phaseLabel = computed(() => {
  switch (feedback.value.phase) {
    case 'pending':
      return '正在另存为';
    case 'saved':
      return '已另存为';
    case 'canceled':
      return '已取消';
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

// 从本机 JSON 文件加载完整配置并自动应用：设备 → 测量 → 反馈。
const importState = computed(() => scope.configImport);
const importBusy = computed(() =>
  ['reading', 'validating', 'applying_device', 'applying_restore'].includes(importState.value.phase),
);
const importHint = computed(() => configImportBlockedReason());
const importPhaseLabel = computed(() => {
  switch (importState.value.phase) {
    case 'reading':
      return '读取文件';
    case 'validating':
      return '校验配置';
    case 'applying_device':
      return '应用设备';
    case 'applying_restore':
      return '应用测量与反馈';
    case 'applied':
      return '已应用';
    case 'partial':
      return '测量已生效 · 反馈未恢复';
    case 'failed':
      return '未生效';
    case 'unknown':
      return '结果未知';
    default:
      return '';
  }
});
const importClass = computed(() => {
  switch (importState.value.phase) {
    case 'reading':
    case 'validating':
    case 'applying_device':
    case 'applying_restore':
      return 'pending';
    case 'applied':
      return 'applied';
    case 'partial':
      return 'partial';
    case 'unknown':
      return 'unknown';
    case 'failed':
      return 'failed';
    default:
      return 'idle';
  }
});
const importApplied = computed(() =>
  ['applying_restore', 'applied', 'partial'].includes(importState.value.phase),
);

async function onImportFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement | null;
  const file = input?.files?.[0] ?? null;
  // 清空选择，允许连续加载同一个文件；文件内容已在 file 对象中。
  if (input) input.value = '';
  if (!file || importHint.value) return;
  await importConfigFile(file);
}

async function onSave(): Promise<void> {
  if (!canSave.value) return;
  await saveConfig();
}

async function onReload(): Promise<void> {
  if (!canReload.value) return;
  await reloadConfig();
}

async function onRestoreDraft(): Promise<void> {
  if (!canRestore.value) return;
  await restoreDraftMeasurementsAndFeedback();
}

// 只预览当前配置文档中的原值。格式是否可恢复由共享 Control 执行时裁决。
const fileWorkers = computed(() => {
  if (!Array.isArray(feedbackRaw.value)) return [];
  return feedbackRaw.value.map(item => {
    const row = asRecord(item);
    const target = asRecord(row.target);
    const preset = asRecord(row.pid_config).preset_value;
    return {
      id: typeof row.worker_id === 'string' ? row.worker_id : '—',
      tag: typeof row.measurement_key === 'string' ? row.measurement_key : '—',
      value: typeof preset === 'number' ? preset : '—',
      chain: row.target === null ? '无目标' : typeof target.type === 'string' ? target.type.replace(/Target$/, '') : '—',
      address: typeof target.ip === 'string' ? target.ip + (typeof target.port === 'number' ? ':' + target.port : '') : '',
    };
  });
});
</script>

<template>
  <div class="tools-grid config-manager" data-testid="config-panel">
    <article class="surface tool-pane">
      <header class="instrument-bar grain">
        <h2>配置文件</h2>
        <span class="quiet" data-testid="config-source" :data-source="sourceRaw">{{ sourceText }}</span>
        <span class="grow"></span>
        <span class="quiet" data-testid="config-loaded-at">读取于 {{ formatDateTime(scope.configLoadedAt) }}</span>
      </header>
      <div class="scroll-pane file-draft" data-testid="config-draft-summary">
        <div class="section-line"><h3>将另存的草稿</h3></div>
        <div class="file-row">
          <strong>设备</strong>
          <div>{{ scope.deviceDraft.params.device_name || '—' }} · {{ scope.deviceDraft.params.ai_channels || '—' }}
            <p class="quiet mono">{{ scope.deviceDraft.config.sample_rate ?? '—' }} Sa/s · {{ scope.deviceDraft.config.record_length ?? '—' }} 点</p>
          </div>
          <button class="inline-key" @click="openTool('device')">核对设备 ↗</button>
        </div>
        <div class="file-row">
          <strong>测量</strong>
          <div>{{ scope.measurementDraft.length }} 项测量
            <p class="quiet">{{ scope.state?.measurement.known ? '当前生效 ' + scope.state.measurement.specs.length + ' 项 · v' + scope.state.measurement.revision : '生效版本未知' }}</p>
          </div>
          <button class="inline-key" @click="openTool('measurements')">核对测量 ↗</button>
        </div>
        <div class="file-row">
          <strong>反馈</strong>
          <div>
            <span data-testid="config-feedback-workers">{{ feedbackConfigText }}</span>
            <p class="quiet" data-testid="config-feedback-source">{{ feedbackSourceText }}</p>
          </div>
          <button class="inline-key" @click="openTool('feedback')">查看运行任务 ↗</button>
        </div>
        <p data-testid="config-feedback-note" class="file-note">反馈任务管理里的增删与参数修改只作用于运行任务，不会改写这里显示的文件内容。另存为时 <code>feedback_workers</code> 取自当前运行任务（含面板里改过的目标 device_id/IP/端口、PID 与任务增删）；只有读取当前运行任务失败时才沿用文件里的列表。</p>
        <div class="section-line">
          <h3>保留的文件内容</h3>
          <span class="quiet" data-testid="config-top-keys">{{ topLevelKeys.length }} 个顶层字段</span>
        </div>
        <dl class="facts">
          <dt>通道配置</dt><dd data-testid="config-channels">{{ channelsCount === null ? '—' : channelsCount + ' 项' }}</dd>
          <dt>额外字段</dt><dd class="mono" data-testid="config-extra-keys">{{ otherKeys.join(' · ') || '无' }}</dd>
          <dt>全部字段</dt><dd class="mono" data-testid="config-top-keys-list">{{ topLevelKeys.join(' · ') || '—' }}</dd>
        </dl>
        <p v-if="sourceRaw === 'missing'" class="warn-box" data-testid="config-missing-notice">未找到服务端配置文件。另存为只导出当前草稿文件，不创建也不改写默认用户配置。</p>
        <p v-else-if="sourceRaw === 'unread' && !scope.configLoading" class="warn-box" data-testid="config-unread-notice">尚未读到配置。重新读取成功后才可另存为。</p>
      </div>
      <div
        v-show="feedback.phase !== 'idle'" class="result-box"
        :class="`result-${feedback.phase}`"
        data-testid="config-status"
        :data-phase="feedback.phase"
        role="status"
        aria-live="polite"
      >
          <div class="result-head">
            <span class="result-badge">{{ phaseLabel }}</span>
            <span v-if="feedback.phase === 'pending'" class="result-meta mono" data-testid="config-pending-request">
              请求 #{{ feedback.localRequestId }} · 等待校验与写入…
            </span>
            <span v-else class="result-meta mono">
              <template v-if="feedback.source">来源 {{ feedback.source }}</template>
              <template v-if="feedback.errorCode"> · {{ feedback.errorCode }}</template>
              <template v-if="feedback.httpStatus !== null"> · HTTP {{ feedback.httpStatus }}</template>
            </span>
          </div>
          <p class="result-message">{{ feedback.message }}</p>

        <p v-if="feedback.phase === 'saved'" class="result-note">已写入文件，未应用到设备、测量或反馈。</p>
        <p v-else-if="feedback.phase === 'reloaded'" class="result-note">已回填设备与测量草稿，未自动应用。</p>
        <p v-else-if="feedback.phase === 'failed' || feedback.phase === 'unknown'" class="result-note">保留了本页草稿，未自动重试。请核对文件内容。</p>
      </div>
      <div
        v-show="importState.phase !== 'idle'"
        class="result-box"
        :class="`result-${importClass}`"
        data-testid="config-import-status"
        :data-phase="importState.phase"
        role="status"
        aria-live="polite"
      >
        <div class="result-head">
          <span class="result-badge">{{ importPhaseLabel }}</span>
          <span class="result-meta mono" data-testid="config-import-file-name">{{ importState.fileName }}</span>
        </div>
        <p class="result-message" data-testid="config-import-message">{{ importState.message }}</p>
        <p v-if="importApplied" class="result-note">
          自动应用顺序：设备 → 测量 → 反馈。真实反馈目标保持暂停，需人工放行；用户配置文件不会被改写。
        </p>
      </div>
      <footer class="pane-foot">
        <span data-testid="config-save-hint" :class="{ warning: saveHint }">{{ saveHint || '重读会替换当前设备与测量草稿' }}</span>
        <span class="grow"></span>
        <label
          class="key file-key"
          :class="{ blocked: importHint !== '' }"
          data-testid="config-import"
          :title="importHint || '选择本机 JSON 配置：替换草稿后自动应用设备、测量与反馈'"
        >
          {{ importBusy ? '正在加载并应用…' : '从文件加载并应用' }}
          <input
            class="sr-only"
            type="file"
            accept=".json,application/json"
            data-testid="config-import-file"
            :disabled="importHint !== ''"
            @change="onImportFile"
          />
        </label>
        <button class="key" data-testid="config-reload" :disabled="!canReload" @click="onReload">{{ scope.configLoading ? '读取中…' : '重新读取配置' }}</button>
        <button class="key locate-key" data-testid="config-save" :disabled="!canSave" @click="onSave">{{ pending ? '另存中…' : '另存为…' }}</button>
      </footer>
    </article>

    <article class="surface tool-pane" data-testid="config-restore-block">
      <header class="instrument-bar grain">
        <h2>恢复到当前服务</h2>
        <span class="grow"></span>
        <span class="quiet" data-testid="config-restore-target-summary">
          测量 {{ scope.measurementDraft.length }} 项 · 反馈 {{ feedbackKind === 'tasks' ? feedbackCount + ' 个任务' : feedbackKind === 'empty' ? '显式 []' : feedbackKind === 'missing' ? '未提供' : '未识别' }}
        </span>
      </header>
      <div class="restore-preview">
        <div class="section-line"><span class="step-index">1</span><h3>提交当前测量草稿</h3></div>
        <p class="quiet">测量生效后，服务端使用实际生效版本恢复反馈。测量失败时不会投递反馈。</p>
        <div class="section-line"><span class="step-index">2</span><h3>恢复文件中的反馈任务</h3></div>
        <p v-if="feedbackKind === 'empty'" class="warn-box" data-testid="config-empty-risk"><strong>反馈列表为空。</strong>恢复将清空运行中的反馈任务。</p>
        <p v-else-if="feedbackKind === 'missing'" class="quiet">文件未提供反馈任务列表，恢复时不投递此批次。</p>
        <p v-else-if="feedbackKind === 'unknown'" class="warn-box">反馈列表格式未识别，提交时将保留原始内容。</p>
        <p v-else class="quiet">成功后用下表替换当前任务。真实目标保持暂停，需在反馈任务管理中人工放行。</p>
      </div>
      <div class="scroll-pane restore-workers">
        <table v-if="fileWorkers.length" class="instrument-table" data-testid="config-worker-preview">
          <caption class="sr-only">配置文件中的反馈任务</caption>
          <thead><tr><th>任务</th><th>订阅测量</th><th>目标值</th><th>输出链路</th></tr></thead>
          <tbody>
            <tr v-for="(w, index) in fileWorkers" :key="index">
              <td>{{ w.id }}</td><td>{{ w.tag }}</td><td>{{ w.value }}</td>
              <td>{{ w.chain }} <span class="quiet">{{ w.address }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div
        v-show="restore.phase !== 'idle'" class="result-box"
        :class="`result-${restore.phase}`"
        data-testid="config-restore-status"
        :data-phase="restore.phase"
        :data-outcome="restore.outcome"
        :data-measurement-revision="restore.measurementRevision ?? ''"
        :data-feedback-ok="restore.feedbackOk === null ? '' : restore.feedbackOk ? 'true' : 'false'"
        :data-restore-id="restore.restoreId ?? ''"
        role="status"
        aria-live="polite"
      >
        <div class="result-head">
            <span class="result-badge">{{ restoreOutcomeLabel }}</span>
            <span v-if="restore.phase === 'pending'" class="result-meta mono" data-testid="config-restore-pending-request">
              请求 #{{ restore.localRequestId }} · 等待恢复回执…
            </span>
            <span v-else class="result-meta mono">
              <template v-if="restore.restoreId !== null">restore #{{ restore.restoreId }}</template>
              <template v-if="restore.outcome"> · outcome {{ restore.outcome }}</template>
              <template v-if="restore.measurementRevision !== null"> · revision v{{ restore.measurementRevision }}</template>
              <template v-if="restore.errorCode"> · {{ restore.errorCode }}</template>
              <template v-if="restore.httpStatus !== null"> · HTTP {{ restore.httpStatus }}</template>
            </span>
          </div>
          <p class="result-message" data-testid="config-restore-message">{{ restore.message }}</p>
          <div class="restore-split">
            <span class="restore-part" data-testid="config-restore-measurement">{{ restoreMeasurementText() }}</span>
            <span class="restore-part" data-testid="config-restore-feedback">{{ restoreFeedbackText() }}</span>
          </div>
        <p v-if="restore.phase === 'cancelled'" class="result-note">旧反馈批次未投递，未自动重试。</p>
        <p v-else-if="['partial','failed','unknown'].includes(restore.phase)" class="result-note">未自动重试。请核对测量版本与反馈列表。</p>
      </div>
      <footer class="pane-foot">
        <span data-testid="config-restore-hint" :class="{ warning: restoreHint }">{{ restoreHint || '不应用设备，不写入文件，不自动放行输出' }}</span>
        <span class="grow"></span>
        <button class="key" data-testid="config-restore-draft" :disabled="!canRestore" @click="onRestoreDraft">
          {{ restorePending ? '正在恢复…' : feedbackKind === 'empty' ? '应用测量并清空反馈' : '应用测量与反馈' }}
        </button>
      </footer>
    </article>
  </div>
</template>
