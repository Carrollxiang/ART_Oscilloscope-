<script setup lang="ts">
/**
 * 受控数值输入：内部保留原始文本（允许中间态），对外只发出 number | null。
 * 空值/非数发出 null，由草稿校验给出明确错误；不会悄悄替换为 0。
 * 其余属性（id、data-testid、aria-*、autocomplete 等）透传到原生 input。
 *
 * 第二阶段新增 `commit` 事件：用户结束编辑（原生 change 或 blur）且数值相对
 * 上次已提交值发生变化时只发一次，供“窗口解锁后数字编辑结束只提交一次”使用；
 * 原生 change 与 blur 不会造成双发。
 */
import { ref, watch } from 'vue';

const props = withDefaults(
  defineProps<{
    modelValue: number | null;
    step?: number | string;
    min?: number;
    max?: number;
    placeholder?: string;
    disabled?: boolean;
    inputmode?: 'decimal' | 'numeric' | 'text';
  }>(),
  {
    step: 'any',
    placeholder: '',
    disabled: false,
    inputmode: 'decimal',
  },
);

const emit = defineEmits<{
  'update:modelValue': [value: number | null];
  commit: [value: number | null];
}>();
defineOptions({ inheritAttrs: false });

function toText(value: number | null): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : '';
}

function parseText(raw: string): number | null {
  if (raw.trim() === '') return null;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

const text = ref<string>(toText(props.modelValue));
/** 最近一次由用户输入发出的值（用于识别父组件回写自己的值）。 */
let lastEmitted: number | null = props.modelValue;
/** 最近一次“已提交”的值：change/blur 时只有相对它发生变化才发 commit。 */
let lastCommitted: number | null = props.modelValue;

watch(
  () => props.modelValue,
  (value) => {
    if (value === lastEmitted) {
      // 父组件回写我们刚发出的值：只同步文本，不重置提交基准。
      const nextText = toText(value);
      if (text.value !== nextText && parseText(text.value) !== value) text.value = nextText;
      return;
    }
    // 外部替换了值（例如切换草稿/配置回读）：同步文本并刷新提交基准。
    lastEmitted = value;
    lastCommitted = value;
    const nextText = toText(value);
    if (text.value !== nextText) text.value = nextText;
  },
);

function onInput(event: Event): void {
  const raw = (event.target as HTMLInputElement).value;
  text.value = raw;
  const value = parseText(raw);
  lastEmitted = value;
  emit('update:modelValue', value);
}

function emitCommit(): void {
  if (lastEmitted === lastCommitted) return;
  lastCommitted = lastEmitted;
  emit('commit', lastEmitted);
}

function onChange(): void {
  emitCommit();
}

function onBlur(): void {
  const nextText = toText(props.modelValue);
  if (text.value !== nextText && parseText(text.value) === props.modelValue) text.value = nextText;
  emitCommit();
}
</script>

<template>
  <input
    v-bind="$attrs"
    class="input num-input"
    type="number"
    :value="text"
    :step="step"
    :min="min"
    :max="max"
    :placeholder="placeholder"
    :disabled="disabled"
    :inputmode="inputmode"
    @input="onInput"
    @change="onChange"
    @blur="onBlur"
  />
</template>
