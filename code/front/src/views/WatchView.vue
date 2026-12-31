<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft, ArrowRight, ChevronLeft, ChevronRight, CircleAlert, ExternalLink,
  FolderOpen, Keyboard, Layers, Play, RefreshCw, Repeat2,
} from 'lucide-vue-next'
import { get, post, query } from '../api'
import { bytes, date, duration } from '../format'
import { useSite } from '../store'
import type { Media, MediaDetail, Page } from '../types'
import CoverImage from '../components/CoverImage.vue'
import PhotoViewer from '../components/PhotoViewer.vue'
import StudioPlayer from '../player/StudioPlayer.vue'

type PlaybackSession = {
  id: string
  version: string
  positionMs: number
  completed: boolean
  hasProgress: boolean
  lastSavedAt: number
  lastQueued: string
}

const route = useRoute()
const router = useRouter()
const site = useSite()
const media = ref<MediaDetail | null>(null)
const error = ref('')
const decodeError = ref(false)
const loading = ref(true)
const theater = ref(false)
const autoNext = ref(true)
const countdown = ref(0)
const autoplay = ref(false)
const poster = ref('')
const suggestions = ref<Media[]>([])
const suggestionsLoading = ref(false)
const photoId = ref('')
const playerHost = ref<HTMLElement | null>(null)
const autoNextKey = 'watch.auto-next.v1'
let controller: AbortController | undefined
let session: PlaybackSession | null = null
let retiringSession: PlaybackSession | null = null
let idleTimer: ReturnType<typeof setTimeout> | undefined
let countdownTimer: ReturnType<typeof setInterval> | undefined
let autoplayId = ''
const progressWrites = new Map<string, Promise<void>>()

const back = computed(() => {
  const value = typeof route.query.from === 'string' ? route.query.from : '/videos'
  return /^\/(videos|photos|sync)(?:\?|$)/.test(value) ? value : '/videos'
})
const listQuery = computed(() => {
  const url = new URL(back.value, 'http://local')
  return {
    q: url.searchParams.get('q') || '',
    sort: url.searchParams.get('sort') || 'newest',
    continueWatching: url.searchParams.get('continue') === 'true',
  }
})
const source = computed(() => media.value
  ? '/api/v1/media/' + encodeURIComponent(media.value.id) + '/content?v=' + encodeURIComponent(media.value.version)
  : '')
const groupItems = computed(() => {
  const seen = new Set([media.value?.id])
  return (media.value?.related || []).filter(item => {
    if (seen.has(item.id)) return false
    seen.add(item.id)
    return true
  })
})
const relatedItems = computed(() => groupItems.value.length ? groupItems.value : suggestions.value)

watch(() => media.value?.cover, (cover, _previous, onCleanup) => {
  poster.value = ''
  if (!cover) return
  const request = new AbortController()
  let retry: ReturnType<typeof setTimeout> | undefined
  let objectUrl = ''
  onCleanup(() => {
    request.abort()
    clearTimeout(retry)
    if (objectUrl) URL.revokeObjectURL(objectUrl)
  })
  async function loadPoster() {
    try {
      const response = await fetch(cover!, { signal: request.signal })
      if (request.signal.aborted) return
      if (response.status === 202) {
        retry = setTimeout(() => { void loadPoster() }, 2000)
        return
      }
      if (!response.ok) return
      const blob = await response.blob()
      if (request.signal.aborted) return
      objectUrl = URL.createObjectURL(blob)
      poster.value = objectUrl
    } catch { /* Playback can start without a poster. */ }
  }
  void loadPoster()
}, { immediate: true })

function cancelNext() {
  clearInterval(countdownTimer)
  countdownTimer = undefined
  countdown.value = 0
}

function saveProgress(current: PlaybackSession) {
  if (!current.hasProgress) return
  const snapshot = { positionMs: current.positionMs, completed: current.completed }
  const key = snapshot.positionMs + ':' + snapshot.completed
  if (key === current.lastQueued) return
  current.lastQueued = key
  current.lastSavedAt = Date.now()
  const previous = progressWrites.get(current.id) || Promise.resolve()
  const write = previous.then(async () => {
    try {
      await post('/media/' + encodeURIComponent(current.id) + '/progress', {
        version: current.version, ...snapshot,
      })
    } catch {
      if (current.lastQueued === key) current.lastQueued = ''
    }
  })
  progressWrites.set(current.id, write)
  void write.then(() => { if (progressWrites.get(current.id) === write) progressWrites.delete(current.id) })
}

function closeSession() {
  clearTimeout(idleTimer)
  idleTimer = undefined
  cancelNext()
  if (session) {
    const previous = session
    saveProgress(previous)
    retiringSession = previous
    void nextTick(() => { if (retiringSession === previous) retiringSession = null })
  }
  session = null
}

function startNext() {
  if (!autoNext.value || !media.value?.nextId) return
  cancelNext()
  countdown.value = 3
  countdownTimer = setInterval(() => {
    if (countdown.value <= 1) {
      const id = media.value?.nextId
      cancelNext()
      if (id) go(id)
    } else {
      countdown.value--
    }
  }, 1000)
}

function onProgress(positionMs: number, completed: boolean) {
  const current = session || retiringSession
  if (!current || !Number.isFinite(positionMs) || positionMs < 0) return
  if (!session) {
    current.positionMs = Math.floor(positionMs)
    current.completed = completed
    current.hasProgress = true
    saveProgress(current)
    return
  }
  if (decodeError.value) decodeError.value = false
  if (current.completed && !completed) cancelNext()
  current.positionMs = Math.floor(positionMs)
  current.completed = completed
  current.hasProgress = true
  clearTimeout(idleTimer)
  if (completed) {
    saveProgress(current)
    startNext()
    return
  }
  if (Date.now() - current.lastSavedAt >= 10000) saveProgress(current)
  // A pause or seek stops the regular progress events, so save the final position.
  idleTimer = setTimeout(() => saveProgress(current), 1800)
}

async function loadMedia(id: string) {
  const shouldPlay = autoplayId === id || route.query.play === '1'
  closeSession()
  controller?.abort()
  controller = new AbortController()
  const current = controller
  media.value = null
  error.value = ''
  decodeError.value = false
  loading.value = true
  photoId.value = ''
  autoplay.value = false
  suggestions.value = []
  suggestionsLoading.value = false
  if (autoplayId && autoplayId !== id) autoplayId = ''
  // Let the player clear the old source before attaching the new session.
  await nextTick()
  if (current.signal.aborted) return
  try {
    const detail = await get<MediaDetail>('/media/' + encodeURIComponent(id) + '?' + query(listQuery.value), current.signal)
    if (current.signal.aborted) return
    session = {
      id: detail.id, version: detail.version,
      positionMs: detail.completed ? 0 : Math.max(0, detail.positionMs || 0),
      completed: false, hasProgress: false, lastSavedAt: Date.now(),
      lastQueued: '',
    }
    autoplay.value = shouldPlay
    autoplayId = ''
    media.value = detail
    if (detail.kind === 'video' && !detail.related.some(item => item.id !== detail.id)) {
      void loadSuggestions(detail, current.signal)
    }
  } catch (e) {
    if (!current.signal.aborted) error.value = e instanceof Error ? e.message : '无法加载媒体'
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}

async function loadSuggestions(detail: MediaDetail, signal: AbortSignal) {
  suggestionsLoading.value = true
  let items: Media[] = []
  try {
    const page = await get<Page<Media>>('/library?' + query({
      kind: 'video', sort: listQuery.value.sort, page: 1, pageSize: 24,
    }), signal)
    items = page.items
  } catch { /* The next video can still be shown if the list is unavailable. */ }
  if (signal.aborted) return
  if (detail.nextId && detail.nextId !== detail.id && !items.some(item => item.id === detail.nextId)) {
    try {
      const next = await get<MediaDetail>('/media/' + encodeURIComponent(detail.nextId) + '?' + query(listQuery.value), signal)
      items.unshift(next)
    } catch { /* Keep the available list if the next video cannot be loaded. */ }
  }
  if (signal.aborted) return
  const seen = new Set([detail.id])
  const next = items.find(item => item.id === detail.nextId)
  suggestions.value = [...(next ? [next] : []), ...items].filter(item => {
    if (item.kind !== 'video' || seen.has(item.id)) return false
    seen.add(item.id)
    return true
  }).slice(0, 8)
  suggestionsLoading.value = false
}

watch([() => String(route.params.id), () => route.query.play], ([id]) => { void loadMedia(id) }, { immediate: true })

function go(id: string | null | undefined) {
  if (!id || id === media.value?.id) return
  cancelNext()
  autoplayId = id
  void router.push({ path: '/watch/' + encodeURIComponent(id), query: { from: back.value } }).then(failure => {
    if (failure && autoplayId === id) autoplayId = ''
  }).catch(() => { if (autoplayId === id) autoplayId = '' })
}

function openRelated(item: Media) {
  if (item.kind === 'photo') photoId.value = item.id
  else go(item.id)
}

function toggleAutoNext() {
  autoNext.value = !autoNext.value
  if (!autoNext.value) cancelNext()
  try { window.localStorage.setItem(autoNextKey, String(autoNext.value)) } catch { /* Storage is optional. */ }
}

async function local(action: 'open' | 'reveal') {
  if (!media.value) return
  const id = media.value.id
  try {
    await post('/media/' + encodeURIComponent(id) + '/' + action)
    site.notify(action === 'open' ? '已请求本机打开' : '已在访达定位')
  } catch (e) {
    site.notify(e instanceof Error ? e.message : '本机操作失败')
  }
}

function saveOnHide() {
  if (document.visibilityState === 'hidden' && session) saveProgress(session)
}

function onPageHide() {
  if (session) saveProgress(session)
}

function onKeydown(event: KeyboardEvent) {
  if (!media.value || photoId.value || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return
  const target = event.target
  if (!(target instanceof HTMLElement) || target.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')) return
  if (event.key === '[' || event.key === ']') {
    const id = event.key === '[' ? media.value.previousId : media.value.nextId
    if (id) { event.preventDefault(); go(id) }
    return
  }
  if (playerHost.value?.contains(target)) return
  if (event.key === ' ' && target.closest('button, a, summary, [role="button"]')) return
  if (![' ', 'ArrowLeft', 'ArrowRight', 'f', 'F', 'm', 'M'].includes(event.key)) return
  const player = playerHost.value?.querySelector<HTMLElement>('.studio-player')
  if (!player) return
  const forwarded = new KeyboardEvent('keydown', {
    key: event.key, code: event.code, shiftKey: event.shiftKey, bubbles: true, cancelable: true,
  })
  player.focus({ preventScroll: true })
  if (!player.dispatchEvent(forwarded)) event.preventDefault()
}

onMounted(() => {
  try { autoNext.value = window.localStorage.getItem(autoNextKey) !== 'false' } catch { /* Storage is optional. */ }
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('pagehide', onPageHide)
  document.addEventListener('visibilitychange', saveOnHide)
})

onBeforeUnmount(() => {
  closeSession()
  controller?.abort()
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pagehide', onPageHide)
  document.removeEventListener('visibilitychange', saveOnHide)
})
</script>

<template>
  <div class="watch-page" :class="{ 'is-theater': theater }">
    <div class="watch-top">
      <button type="button" class="back-button" @click="router.push(back)">
        <ArrowLeft :size="17" /> 返回列表
      </button>
      <span v-if="theater" class="theater-label">剧场模式</span>
    </div>

    <div v-if="error" class="load-error" role="alert">
      <CircleAlert :size="26" />
      <h1>无法加载媒体</h1>
      <p>{{ error }}</p>
      <button type="button" class="action-button" @click="loadMedia(String(route.params.id))">
        <RefreshCw :size="16" /> 重试
      </button>
    </div>

    <div v-show="!error" class="watch-layout">
      <div class="watch-main">
        <div ref="playerHost" class="player-host">
          <StudioPlayer
            :src="source"
            :poster="poster || undefined"
            :title="media?.title"
            :start-ms="media && !media.completed ? media.positionMs : 0"
            :autoplay="autoplay"
            :has-prev="!!media?.previousId"
            :has-next="!!media?.nextId"
            @progress="onProgress"
            @prev="go(media?.previousId)"
            @next="go(media?.nextId)"
            @error="decodeError = true"
            @theater="theater = !theater"
          />
          <div v-if="loading" class="player-loading" role="status" aria-label="正在加载视频信息">
            <span class="loading-dot" />
          </div>
        </div>

        <template v-if="media">
          <div v-if="decodeError" class="warning" role="alert">
            <CircleAlert :size="19" />
            <span>浏览器无法加载或解码此视频，可尝试本机打开。</span>
            <button type="button" @click="local('open')">本机打开 <ArrowRight :size="15" /></button>
          </div>
          <div v-if="countdown" class="next-notice" role="status">
            <span><Play :size="16" /> {{ countdown }} 秒后播放下一条</span>
            <button type="button" @click="cancelNext">取消</button>
          </div>

          <section class="watch-info">
            <h1>{{ media.title }}</h1>
            <div class="media-meta">
              <span>{{ date(media.date) }}</span><i />
              <span>{{ duration(media.durationMs) }}</span><i />
              <span>{{ bytes(media.bytes) }}</span>
              <template v-if="media.codec"><i /><span>{{ media.codec }}</span></template>
            </div>
            <p v-if="media.groupTitle" class="group-message"><Layers :size="14" /> 所属消息组：{{ media.groupTitle }}</p>
            <div class="watch-actions">
              <div class="action-group">
                <button type="button" class="action-button" @click="local('open')">
                  <ExternalLink :size="16" /> 本机打开
                </button>
                <button type="button" class="action-button" @click="local('reveal')">
                  <FolderOpen :size="16" /> 访达定位
                </button>
              </div>
              <button type="button" class="action-button auto-button" role="switch"
                :aria-checked="autoNext" @click="toggleAutoNext">
                <Repeat2 :size="16" /> 自动连播 <span class="switch-track" aria-hidden="true"><i /></span>
              </button>
            </div>
          </section>

          <nav class="episode-nav" aria-label="视频切换">
            <button type="button" :disabled="!media.previousId" @click="go(media.previousId)">
              <ChevronLeft :size="18" /> 上一条
            </button>
            <button type="button" :disabled="!media.nextId" @click="go(media.nextId)">
              下一条 <ChevronRight :size="18" />
            </button>
          </nav>

          <section v-if="media.caption" class="caption-panel">
            <h2>媒体说明</h2>
            <p>{{ media.caption }}</p>
          </section>
          <details class="shortcuts">
            <summary><Keyboard :size="16" /> 键盘快捷键</summary>
            <p>空格 播放或暂停 · ← / → 快退或快进 · F 全屏 · M 静音 · [ / ] 上一条或下一条</p>
          </details>
        </template>
      </div>

      <aside v-if="media && (media.kind === 'video' || relatedItems.length)" class="related-panel" aria-label="相关推荐">
        <div class="related-heading">
          <div>
            <h2>{{ groupItems.length ? '相关推荐' : relatedItems[0]?.id === media.nextId ? '接下来播放' : '更多视频' }}</h2>
            <p v-if="groupItems.length"><Layers :size="14" /> 同组媒体与版本</p>
          </div>
          <span>{{ relatedItems.length }}</span>
        </div>
        <p v-if="!relatedItems.length" class="related-empty">{{ suggestionsLoading ? '正在加载更多视频…' : '暂无更多视频' }}</p>
        <div class="related-list">
          <button v-for="item in relatedItems" :key="item.id" type="button" class="related-item" @click="openRelated(item)">
            <span class="related-cover">
              <CoverImage :src="item.cover" :kind="item.kind" />
              <span v-if="item.kind === 'video' && item.durationMs" class="cover-duration">{{ duration(item.durationMs) }}</span>
            </span>
            <span class="related-info">
              <strong>{{ item.title }}</strong>
              <small>{{ item.kind === 'photo' ? '图片' : '视频' }} · {{ date(item.date) }}</small>
              <small v-if="item.versions > 1">{{ item.versions }} 个版本</small>
            </span>
          </button>
        </div>
      </aside>
    </div>
    <PhotoViewer v-if="photoId" :initial-id="photoId" :list-query="{}" @close="photoId = ''" />
  </div>
</template>

<style scoped>
.watch-page {
  box-sizing: border-box;
  width: 100%;
  max-width: 1680px;
  min-width: 0;
  margin: 0 auto;
  color: #e8e9ed;
}
.watch-page *, .watch-page *::before, .watch-page *::after { box-sizing: border-box; }
.watch-top, .watch-actions, .action-group, .episode-nav, .related-heading, .media-meta {
  display: flex;
  align-items: center;
}
.watch-top { justify-content: space-between; gap: 12px; margin-bottom: 16px; }
button { font: inherit; cursor: pointer; }
button:focus-visible, summary:focus-visible { outline: 2px solid #ff8278; outline-offset: 3px; }
.back-button, .action-button, .episode-nav button, .warning button, .next-notice button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-width: 0;
  border: 0;
  color: inherit;
}
.back-button {
  padding: 5px 0;
  background: transparent;
  color: #b4b6bf;
  font-size: 14px;
}
.back-button:hover { color: #fff; }
.theater-label { color: #a5a7b0; font-size: 13px; }
.watch-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: start;
  gap: 26px;
}
.watch-main, .related-panel { min-width: 0; }
.player-host {
  position: relative;
  min-width: 0;
  overflow: hidden;
  border-radius: 12px;
  background: #101114;
}
.player-host :deep(.studio-player) { display: block; }
.player-host :deep(.player-controls) { pointer-events: none; }
.player-host :deep(.player-controls:not(.controls-hidden) > *) { pointer-events: auto; }
.player-loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: #101114;
}
.loading-dot {
  width: 26px;
  height: 26px;
  border: 2px solid #ffffff30;
  border-top-color: #e5e7eb;
  border-radius: 50%;
  animation: loading-spin .8s linear infinite;
}
@keyframes loading-spin { to { transform: rotate(360deg); } }
.watch-info { padding: 19px 0 16px; border-bottom: 1px solid #ffffff16; }
.watch-info h1, .load-error h1 {
  margin: 0;
  color: #f4f4f5;
  font-size: clamp(21px, 2.2vw, 32px);
  font-weight: 650;
  line-height: 1.3;
  overflow-wrap: anywhere;
}
.media-meta {
  flex-wrap: wrap;
  gap: 7px 10px;
  margin-top: 9px;
  color: #a4a6af;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.media-meta i {
  flex: 0 0 3px;
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: #777a84;
}
.watch-actions { flex-wrap: wrap; justify-content: space-between; gap: 10px; margin-top: 17px; }
.action-group { flex-wrap: wrap; gap: 8px; }
.action-button, .episode-nav button {
  min-height: 38px;
  padding: 8px 13px;
  border-radius: 20px;
  background: #292b31;
  color: #e5e6eb;
  font-size: 14px;
  font-weight: 550;
  line-height: 1.25;
}
.action-button:hover, .episode-nav button:not(:disabled):hover { background: #383b43; color: #fff; }
.auto-button { gap: 8px; }
.switch-track {
  position: relative;
  display: inline-block;
  flex: 0 0 30px;
  width: 30px;
  height: 17px;
  border-radius: 12px;
  background: #626570;
  transition: background .18s ease;
}
.switch-track i {
  position: absolute;
  top: 3px;
  left: 3px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: #fff;
  transition: transform .18s ease;
}
.auto-button[aria-checked="true"] .switch-track { background: #bc5148; }
.auto-button[aria-checked="true"] .switch-track i { transform: translateX(13px); }
.episode-nav { justify-content: space-between; gap: 10px; padding: 15px 0; }
.episode-nav button:disabled { color: #777a84; background: #212329; cursor: default; }
.caption-panel { padding: 16px; border-radius: 12px; background: #202126; }
.caption-panel h2, .related-heading h2 {
  margin: 0;
  color: #f1f1f3;
  font-size: 18px;
  font-weight: 650;
  line-height: 1.35;
}
.caption-panel p {
  margin: 8px 0 0;
  color: #c7c8cf;
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.shortcuts { margin-top: 15px; color: #9fa1ab; font-size: 13px; }
.shortcuts summary { display: inline-flex; align-items: center; gap: 7px; cursor: pointer; }
.shortcuts p { margin: 8px 0 0; line-height: 1.6; }
.related-heading { justify-content: space-between; gap: 10px; margin-bottom: 12px; }
.related-heading p {
  display: flex;
  align-items: center;
  gap: 5px;
  margin: 4px 0 0;
  color: #a0a2ac;
  font-size: 13px;
}
.related-heading > span {
  padding: 4px 9px;
  border-radius: 14px;
  background: #292b31;
  color: #c4c6ce;
  font-size: 12px;
}
.related-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; }
.related-empty { color: #a1a3ad; font-size: 13px; }
.related-item {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  width: 100%;
  min-width: 0;
  padding: 6px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: inherit;
  text-align: left;
}
.related-item:hover { background: #24262c; }
.related-cover {
  position: relative;
  display: block;
  flex: 0 0 42%;
  max-width: 156px;
  min-width: 0;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  border-radius: 8px;
  background: #25272d;
}
.related-cover :deep(.cover-image), .related-cover :deep(img) { width: 100%; height: 100%; }
.related-cover :deep(img) { display: block; object-fit: cover; }
.cover-duration {
  position: absolute;
  right: 4px;
  bottom: 4px;
  padding: 2px 4px;
  border-radius: 4px;
  background: #111d;
  color: #fff;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.related-info { display: grid; min-width: 0; gap: 4px; }
.related-info strong {
  display: -webkit-box;
  overflow: hidden;
  color: #e6e7eb;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.related-info small { color: #a1a3ad; font-size: 12px; line-height: 1.35; overflow-wrap: anywhere; }
.warning, .next-notice {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding: 11px 13px;
  border-radius: 10px;
  background: #302626;
  color: #f1d2ce;
  font-size: 14px;
  line-height: 1.4;
}
.warning span { flex: 1 1 180px; }
.warning button, .next-notice button {
  padding: 5px 8px;
  border-radius: 6px;
  background: #ffffff14;
  color: #fff;
  font-size: 13px;
}
.next-notice { justify-content: space-between; background: #292b31; color: #e5e6eb; }
.next-notice span { display: inline-flex; align-items: center; gap: 7px; }
.load-error {
  display: grid;
  justify-items: start;
  gap: 10px;
  padding: 24px 0;
  color: #b4b6bf;
}
.load-error p { margin: 0; overflow-wrap: anywhere; }
@media (min-width: 1000px) {
  .watch-layout:has(.related-panel) { grid-template-columns: minmax(0, 1fr) clamp(260px, 27%, 360px); }
  .is-theater .watch-layout:has(.related-panel) { grid-template-columns: minmax(0, 1fr); }
}
@media (min-width: 761px) {
  .is-theater .related-list { grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }
}
@media (min-width: 761px) and (max-width: 999px) and (min-height: 461px) {
  .related-list { grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }
}
@media (max-width: 600px) {
  .watch-top { margin-bottom: 10px; }
  .back-button { min-height: 36px; }
  .player-host { margin-inline: -16px; border-radius: 0; }
  .watch-layout { gap: 20px; }
  .watch-info { padding-top: 14px; }
  .watch-info h1 { font-size: 22px; }
  .watch-actions { justify-content: flex-start; margin-top: 13px; }
  .action-button, .episode-nav button { min-height: 44px; }
  .related-list { grid-template-columns: minmax(0, 1fr); }
  .related-item { padding: 5px 0; }
  .related-cover { flex-basis: 42%; }
}
@media (max-width: 760px) {
  .watch-layout { display: flex; flex-direction: column; align-items: stretch; gap: 0; }
  .watch-main { display: contents; }
  .watch-layout > * { width: 100%; }
  .related-panel { order: 1; margin: 10px 0 16px; }
  .caption-panel, .shortcuts { order: 2; }
}
@media (max-width: 480px) {
  .player-host :deep(.wide-option) { display: none; }
  .player-host :deep(.compact-menu-button) { display: grid; }
}
@media (max-width: 380px) {
  .player-host :deep(.time-label) {
    position: absolute;
    top: 6px;
    left: 8px;
    margin: 0;
  }
}
@media (max-height: 460px) and (orientation: landscape) {
  .watch-top { margin-bottom: 8px; }
  .related-list, .is-theater .related-list { grid-template-columns: minmax(0, 1fr); }
}
@media (prefers-reduced-motion: reduce) {
  .loading-dot { animation-duration: 1.6s; }
  .switch-track, .switch-track i { transition: none; }
}
</style>
