<script setup lang="ts">
defineProps<{ checked: boolean; mixed?: boolean; disabled?: boolean; label: string }>()
const emit = defineEmits<{ change: [boolean] }>()
</script>
<template>
  <label class="check-control" :class="{ disabled }">
    <input type="checkbox" :checked="checked" :indeterminate.prop="!!mixed" :disabled="disabled"
      :aria-label="label" @change="emit('change', ($event.target as HTMLInputElement).checked)" />
    <span class="check-paint" :class="{ checked, mixed }" aria-hidden="true">
      <svg v-if="mixed" viewBox="0 0 16 16"><path d="M3 8h10" /></svg>
      <svg v-else-if="checked" viewBox="0 0 16 16"><path d="m3 8 3.3 3.3L13 4.5" /></svg>
    </span>
  </label>
</template>
