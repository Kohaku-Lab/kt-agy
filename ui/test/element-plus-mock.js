// Native-element doubles of the Element Plus controls the UI uses.
export const ElSelect = {
  name: "ElSelect",
  inheritAttrs: false,
  props: { modelValue: { default: "" }, disabled: Boolean, size: String, emptyValues: Array },
  emits: ["update:modelValue"],
  template: `<select v-bind="$attrs" :value="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.value)"><slot /></select>`,
}

export const ElOption = {
  name: "ElOption",
  props: { value: { default: "" }, label: String },
  template: `<option :value="value">{{ label }}</option>`,
}

export const ElInput = {
  name: "ElInput",
  inheritAttrs: false,
  props: { modelValue: { default: "" }, disabled: Boolean, size: String },
  emits: ["update:modelValue"],
  template: `<input v-bind="$attrs" :value="modelValue" :disabled="disabled" @input="$emit('update:modelValue', $event.target.value)" />`,
}

export const ElTag = {
  name: "ElTag",
  props: { type: String, size: String, effect: String },
  template: `<span :data-tag-type="type"><slot /></span>`,
}

export const ElPopover = {
  name: "ElPopover",
  props: { trigger: String, width: [Number, String], placement: String },
  template: `<div data-popover-root><slot name="reference" /><div data-popover-body><slot /></div></div>`,
}
