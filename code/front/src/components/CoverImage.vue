<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { Clapperboard, Image as ImageIcon } from 'lucide-vue-next'
import type { MediaKind } from '../types'

const props = defineProps<{ src: string; kind: MediaKind }>()
const element = ref<HTMLElement>()
const image = ref('')
const failed = ref(false)
let observer: IntersectionObserver | undefined
let controller: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let visible = false
function clear() {
  controller?.abort()
  clearTimeout(timer)
  if (image.value) URL.revokeObjectURL(image.value)
  image.value = ''
  failed.value = false
}
async function load() {
  if (!visible || !props.src) return
  controller?.abort()
  controller = new AbortController()
  const signal = controller.signal
  try {
    const response = await fetch(props.src, { signal })
    if (response.status === 202) {
      timer = setTimeout(() => { void load() }, 2000)
      return
    }
    if (!response.ok) throw new Error('cover')
    const blob = await response.blob()
    if (!signal.aborted) image.value = URL.createObjectURL(blob)
  } catch { if (!signal.aborted) failed.value = true }
}
onMounted(() => {
  if (!('IntersectionObserver' in window)) { visible = true; void load(); return }
  observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) {
      visible = true
      observer?.disconnect()
      void load()
    }
  }, { rootMargin: '120px' })
  if (element.value) observer.observe(element.value)
})
watch(() => props.src, () => { clear(); if (visible) void load() })
onUnmounted(() => { observer?.disconnect(); clear() })
</script>

<template>
  <div ref="element" class="cover-image" :class="{ 'cover-failed': failed }" aria-hidden="true">
    <img v-if="image" :src="image" alt="" />
    <span v-else class="cover-placeholder"><component :is="kind === 'video' ? Clapperboard : ImageIcon" :size="29" stroke-width="1.4" /></span>
  </div>
</template>
