<script setup lang="ts">
/**
 * 受控数值输入：内部保留原始文本（允许中间态），对外只发出 number | null。
 * 空值/非数发出 null，由草稿校验给出明确错误；不会悄悄替换为 0。
 * 其余属性（id、data-testid、aria-*、autocomplete 等）透传到原生 input。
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

const emit = defineEmits<{ 'update:modelValue': [value: number | null] }>();
defineOptions({ inheritAttrs: false });

function toText(value: number | null): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : '';
}

const text = ref<string>(toText(props.modelValue));

watch(
  () => props.modelValue,
  (value) => {
    if (value === null || !Number.isFinite(value)) {
      if (text.value !== '') text.value = '';
      return;
    }
    const parsed = text.value.trim() === '' ? null : Number(text.value);
    if (parsed !== value) text.value = String(value);
  },
);

function onInput(event: Event): void {
  const raw = (event.target as HTMLInputElement).value;
  text.value = raw;
  if (raw.trim() === '') {
    emit('update:modelValue', null);
    return;
  }
  const value = Number(raw);
  emit('update:modelValue', Number.isFinite(value) ? value : null);
}

function onBlur(): void {
  text.value = toText(props.modelValue);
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
    @blur="onBlur"
  />
</template>
