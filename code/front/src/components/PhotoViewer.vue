<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronLeft, ChevronRight, FolderOpen, ExternalLink, Layers } from 'lucide-vue-next'
import { get, post, query } from '../api'
import { useSite } from '../store'
import type { MediaDetail } from '../types'
import { bytes, date } from '../format'
import ModalFrame from './ModalFrame.vue'
import CoverImage from './CoverImage.vue'
const props = defineProps<{ initialId: string; listQuery: Record<string, string | number | boolean | undefined> }>()
const emit = defineEmits<{ close: [] }>()
const router = useRouter()
const site = useSite()
const id = ref(props.initialId)
const media = ref<MediaDetail | null>(null)
const error = ref('')
let controller: AbortController | undefined
let preloaded: HTMLImageElement[] = []
function clearPreload() {
  for (const img of preloaded) img.src = ''
  preloaded = []
}
watch(id, async value => {
  controller?.abort()
  clearPreload()
  controller = new AbortController()
  const signal = controller.signal
  media.value = null
  error.value = ''
  try {
    const detail = await get<MediaDetail>('/media/' + encodeURIComponent(value) + '?' + query(props.listQuery), signal)
    if (signal.aborted) return
    media.value = detail
    for (const [neighbor, version] of [[detail.previousId, detail.previousVersion], [detail.nextId, detail.nextVersion]] as const) {
      if (!neighbor) continue
      const img = new Image()
      img.src = '/api/v1/media/' + encodeURIComponent(neighbor) + '/content' + (version ? '?v=' + encodeURIComponent(version) : '')
      preloaded.push(img)
    }
  } catch (e) { if (!signal.aborted) error.value = (e as Error).message }
}, { immediate: true })
function key(event: KeyboardEvent) {
  if (event.key === 'ArrowLeft' && media.value?.previousId) id.value = media.value.previousId
  if (event.key === 'ArrowRight' && media.value?.nextId) id.value = media.value.nextId
}
async function local(action: 'open' | 'reveal') {
  try { await post('/media/' + id.value + '/' + action); site.notify(action === 'open' ? '已请求本机打开' : '已在访达定位') }
  catch (e) { site.notify((e as Error).message) }
}
function openRelated(kind: string, nextId: string) {
  if (kind === 'photo') id.value = nextId
  else { emit('close'); void router.push({ path: '/watch/' + nextId, query: { from: '/photos' } }) }
}
onMounted(() => window.addEventListener('keydown', key))
onUnmounted(() => { controller?.abort(); clearPreload(); window.removeEventListener('keydown', key) })
</script>
<template>
  <ModalFrame title="图片预览" wide @close="emit('close')">
    <div class="photo-stage">
      <button class="viewer-arrow" aria-label="上一张" :disabled="!media?.previousId" @click="media?.previousId && (id = media.previousId)"><ChevronLeft /></button>
      <img v-if="media && !error" :src="'/api/v1/media/' + encodeURIComponent(id) + '/content?v=' + encodeURIComponent(media.version)" :alt="media.title" @error="error = '浏览器无法解码此图片，请尝试本机打开。'" />
      <p v-if="error" class="muted">{{ error }}</p>
      <button class="viewer-arrow" aria-label="下一张" :disabled="!media?.nextId" @click="media?.nextId && (id = media.nextId)"><ChevronRight /></button>
    </div>
    <div v-if="media" class="viewer-info">
      <div>
        <strong>{{ media.title }}</strong>
        <p class="muted">{{ date(media.date) }} · {{ bytes(media.bytes) }}</p>
        <p v-if="media.groupTitle" class="group-message"><Layers :size="14" /> 所属消息组：{{ media.groupTitle }}</p>
      </div>
      <div class="button-row">
        <button class="secondary" @click="local('open')"><ExternalLink :size="16" /> 本机打开</button>
        <button class="secondary" @click="local('reveal')"><FolderOpen :size="16" /> 定位</button>
      </div>
    </div>
    <div v-if="media?.related.length" class="related-strip">
      <button v-for="item in media.related" :key="item.id" class="related-thumb" :title="item.title" @click="openRelated(item.kind, item.id)">
        <CoverImage :src="item.cover" :kind="item.kind" />
      </button>
    </div>
  </ModalFrame>
</template>
