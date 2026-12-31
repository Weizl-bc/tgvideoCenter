<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Maximize, Minimize, MoreHorizontal, Pause, PictureInPicture, Play, RectangleHorizontal,
  RotateCcw, RotateCw, SkipBack, SkipForward, Volume1, Volume2, VolumeX, X,
} from 'lucide-vue-next'

const props = withDefaults(defineProps<{
  src: string
  poster?: string
  title?: string
  startMs?: number
  autoplay?: boolean
  hasNext?: boolean
  hasPrev?: boolean
}>(), {
  startMs: 0,
  autoplay: false,
  hasNext: false,
  hasPrev: false,
})

const emit = defineEmits<{
  progress: [positionMs: number, completed: boolean]
  next: []
  prev: []
  error: []
  theater: []
}>()

type WebkitDocument = Document & {
  webkitFullscreenElement?: Element | null
  webkitExitFullscreen?: () => Promise<void> | void
}
type WebkitElement = HTMLElement & {
  webkitRequestFullscreen?: () => Promise<void> | void
}
type BufferSegment = { left: number; width: number }
type Tap = { x: number; side: 'left' | 'right' | 'center'; touch: boolean }

const volumeKey = 'studio-player.volume.v1'
const speeds = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2]
const maxAdaptiveRatio = 1.2
const root = ref<HTMLElement | null>(null)
const video = ref<HTMLVideoElement | null>(null)
const controls = ref<HTMLElement | null>(null)
const speedButton = ref<HTMLButtonElement | null>(null)
const compactButton = ref<HTMLButtonElement | null>(null)
const speedPanel = ref<HTMLElement | null>(null)
const compactPanel = ref<HTMLElement | null>(null)
const timeline = ref<HTMLElement | null>(null)
const duration = ref(0)
const current = ref(0)
const adaptiveRatio = ref<number | null>(null)
const buffered = ref<BufferSegment[]>([])
const playing = ref(false)
const ended = ref(false)
const buffering = ref(false)
const starting = ref(false)
const failure = ref(false)
const visible = ref(true)
const dragging = ref(false)
const hoverTime = ref<number | null>(null)
const hoverPercent = ref(0)
const speedOpen = ref(false)
const compactOpen = ref(false)
const speed = ref(1)
const volume = ref(1)
const muted = ref(false)
const fullscreen = ref(false)
const fallbackFullscreen = ref(false)
const theater = ref(false)
const pipAvailable = ref(false)
const inPip = ref(false)
const skipFeedback = ref<'left' | 'right' | null>(null)

let lastAudibleVolume = 1
let applyingVolume = false
let pendingStartMs = 0
let playAfterLoad = false
let playRequest = 0
let hasStarted = false
let lastEmittedMs = -1
let completedSent = false
let hideTimer: ReturnType<typeof setTimeout> | undefined
let tapTimer: ReturnType<typeof setTimeout> | undefined
let feedbackTimer: ReturnType<typeof setTimeout> | undefined
let pendingTap: Tap | null = null
let surfaceDown: { x: number; y: number } | null = null
let activeTimelinePointer: number | null = null
let speedFromCompact = false
let previousBodyOverflow: string | null = null

const progressPercent = computed(() => duration.value > 0 ? clamp(current.value / duration.value * 100, 0, 100) : 0)
const controlsVisible = computed(() => visible.value || !playing.value || speedOpen.value || compactOpen.value || dragging.value || failure.value)
const effectiveVolume = computed(() => muted.value ? 0 : volume.value)
const timeLabel = computed(() => `${formatTime(current.value)} / ${formatTime(duration.value)}`)

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, Number.isFinite(value) ? value : min))
}

function formatTime(seconds: number) {
  const total = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor(total / 60) % 60
  const remainder = String(total % 60).padStart(2, '0')
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`
}

function readVolume() {
  try {
    const stored = JSON.parse(window.localStorage.getItem(volumeKey) || 'null') as { volume?: number; muted?: boolean; lastAudible?: number } | null
    if (!stored || typeof stored.volume !== 'number' || !Number.isFinite(stored.volume)) return
    volume.value = clamp(stored.volume, 0, 1)
    muted.value = stored.muted === true
    lastAudibleVolume = clamp(stored.lastAudible ?? volume.value, 0.01, 1)
  } catch { /* Storage may be unavailable or contain invalid data. */ }
}

function saveVolume() {
  try {
    window.localStorage.setItem(volumeKey, JSON.stringify({ volume: volume.value, muted: muted.value, lastAudible: lastAudibleVolume }))
  } catch { /* Playback remains usable when storage is disabled. */ }
}

function applyVolume(element: HTMLVideoElement) {
  applyingVolume = true
  try {
    try { element.volume = volume.value } catch { /* Mobile browsers may use system volume. */ }
    element.muted = muted.value
  } catch { /* Some browsers restrict media settings. */ }
  finally { applyingVolume = false }
}

function setVolume(value: number) {
  volume.value = clamp(value, 0, 1)
  if (volume.value > 0) lastAudibleVolume = volume.value
  muted.value = volume.value === 0
  if (video.value) applyVolume(video.value)
  saveVolume()
  showControls()
}

function toggleMute() {
  if (muted.value || volume.value === 0) {
    if (volume.value === 0) volume.value = lastAudibleVolume || 1
    muted.value = false
  } else {
    lastAudibleVolume = volume.value
    muted.value = true
  }
  if (video.value) applyVolume(video.value)
  saveVolume()
  showControls()
}

function syncVolume(event: Event) {
  const element = event.currentTarget as HTMLVideoElement
  if (applyingVolume || element !== video.value) return
  volume.value = clamp(element.volume, 0, 1)
  muted.value = element.muted
  if (volume.value > 0 && !muted.value) lastAudibleVolume = volume.value
  saveVolume()
}

function clearHideTimer() {
  if (hideTimer !== undefined) clearTimeout(hideTimer)
  hideTimer = undefined
}

function hasKeyboardFocus() {
  const active = document.activeElement
  return Boolean(active && controls.value?.contains(active) && active.matches(':focus-visible'))
}

function showControls() {
  visible.value = true
  clearHideTimer()
  if (!playing.value || speedOpen.value || compactOpen.value || dragging.value || failure.value) return
  hideTimer = setTimeout(() => {
    if (!hasKeyboardFocus() && !speedOpen.value && !compactOpen.value && !dragging.value) {
      visible.value = false
      hoverTime.value = null
    }
  }, 2600)
}

function hideControls() {
  clearHideTimer()
  if (playing.value && !speedOpen.value && !compactOpen.value && !dragging.value && !hasKeyboardFocus()) {
    visible.value = false
    hoverTime.value = null
  }
}

function reportProgress(completed = false, force = false) {
  const position = Math.round(current.value * 1000)
  if (completed) {
    if (completedSent) return
    completedSent = true
  } else if (completedSent || (!force && lastEmittedMs >= 0 && Math.abs(position - lastEmittedMs) < 1000)) {
    return
  }
  if (!completed && position === lastEmittedMs) return
  lastEmittedMs = position
  emit('progress', position, completed)
}

function updateBuffered() {
  const element = video.value
  if (!element || duration.value <= 0) {
    buffered.value = []
    return
  }
  const segments: BufferSegment[] = []
  const ranges = element.buffered
  for (let index = 0; index < ranges.length; index++) {
    const start = clamp(ranges.start(index), 0, duration.value)
    const end = clamp(ranges.end(index), start, duration.value)
    if (end > start) segments.push({ left: start / duration.value * 100, width: (end - start) / duration.value * 100 })
  }
  buffered.value = segments
}

function isCurrent(event: Event) {
  return event.currentTarget === video.value
}

function updateVideoRatio(event: Event) {
  if (!isCurrent(event) || !video.value) return
  const { videoWidth, videoHeight } = video.value
  const ratio = videoWidth / videoHeight
  adaptiveRatio.value = Number.isFinite(videoWidth) && Number.isFinite(videoHeight) &&
    videoWidth > 0 && videoHeight > 0 && ratio > 0 && ratio <= maxAdaptiveRatio
    ? ratio
    : null
}

function onMetadata(event: Event) {
  if (!isCurrent(event) || !video.value) return
  const element = video.value
  updateVideoRatio(event)
  duration.value = Number.isFinite(element.duration) ? Math.max(0, element.duration) : 0
  pipAvailable.value = Boolean(document.pictureInPictureEnabled && element.requestPictureInPicture)
  updateBuffered()
  applyPendingStart(element)
  if (playAfterLoad) {
    playAfterLoad = false
    void playVideo()
  }
}

function applyPendingStart(element: HTMLVideoElement) {
  if (pendingStartMs > 0 && duration.value > 0) {
    const target = clamp(pendingStartMs / 1000, 0, duration.value)
    try {
      element.currentTime = target
      current.value = target
      pendingStartMs = 0
    } catch { /* A stream may not yet expose a seekable range. */ }
  }
}

function onCanPlay(event: Event) {
  if (!isCurrent(event) || !video.value) return
  buffering.value = false
  applyPendingStart(video.value)
}

function onDurationChange(event: Event) {
  if (!isCurrent(event) || !video.value) return
  duration.value = Number.isFinite(video.value.duration) ? Math.max(0, video.value.duration) : 0
  updateBuffered()
}

function onTimeUpdate(event: Event) {
  if (!isCurrent(event) || !video.value) return
  current.value = Math.max(0, video.value.currentTime || 0)
  updateBuffered()
  if (!dragging.value) reportProgress()
}

function onPlay(event: Event) {
  if (!isCurrent(event)) return
  hasStarted = true
  playing.value = true
  ended.value = false
  completedSent = false
  starting.value = false
  showControls()
}

function onPlaying(event: Event) {
  if (!isCurrent(event)) return
  buffering.value = false
  starting.value = false
  playing.value = true
  showControls()
}

function onPause(event: Event) {
  if (!isCurrent(event)) return
  if (failure.value || playAfterLoad) return
  playRequest++
  if (video.value) current.value = Math.max(0, video.value.currentTime || 0)
  playing.value = false
  buffering.value = false
  starting.value = false
  showControls()
  if (!dragging.value) reportProgress(false, true)
}

function onWaiting(event: Event) {
  if (!isCurrent(event)) return
  if (playing.value || starting.value) buffering.value = true
  showControls()
}

function onEnded(event: Event) {
  if (!isCurrent(event)) return
  if (duration.value > 0) current.value = duration.value
  playing.value = false
  ended.value = true
  buffering.value = false
  starting.value = false
  speedOpen.value = false
  compactOpen.value = false
  showControls()
  reportProgress(true, true)
}

function onError(event: Event) {
  if (!isCurrent(event)) return
  showFailure()
}

function showFailure() {
  if (!failure.value) emit('error')
  failure.value = true
  playing.value = false
  buffering.value = false
  starting.value = false
  speedOpen.value = false
  compactOpen.value = false
  showControls()
}

async function playVideo() {
  const element = video.value
  if (!element || !props.src || failure.value) return
  playAfterLoad = false
  if (ended.value) {
    seekTo(0)
    ended.value = false
    completedSent = false
  }
  const request = ++playRequest
  starting.value = true
  try {
    await element.play()
  } catch (error) {
    if (element !== video.value || request !== playRequest) return
    const name = typeof error === 'object' && error !== null && 'name' in error ? error.name : ''
    if (name !== 'NotAllowedError' && name !== 'AbortError') {
      showFailure()
      return
    }
    // The browser can deny autoplay. Keep the play button available.
    starting.value = false
    buffering.value = false
    playing.value = false
    showControls()
  }
}

function togglePlayback() {
  if (failure.value) return
  if (playing.value || starting.value) {
    video.value?.pause()
    starting.value = false
  } else {
    void playVideo()
  }
  showControls()
}

function seekTo(seconds: number) {
  const element = video.value
  if (!element || duration.value <= 0) return
  const target = clamp(seconds, 0, duration.value)
  try {
    element.currentTime = target
    current.value = target
    if (target < duration.value) {
      ended.value = false
      completedSent = false
    }
  } catch { /* A seek may be unavailable until the stream is ready. */ }
}

function seekBy(seconds: number) {
  seekTo(current.value + seconds)
  reportProgress(false, true)
  showControls()
}

function onSeekInput(event: Event) {
  if (dragging.value) return
  const value = Number((event.target as HTMLInputElement).value)
  seekTo(value)
  hoverTime.value = current.value
  hoverPercent.value = progressPercent.value
  reportProgress(false, true)
  showControls()
}

function pointerTimelinePosition(event: PointerEvent) {
  if (!timeline.value || duration.value <= 0) return null
  const rect = timeline.value.getBoundingClientRect()
  if (!rect.width) return null
  const ratio = clamp((event.clientX - rect.left) / rect.width, 0, 1)
  return { ratio, seconds: duration.value * ratio }
}

function seekByPointer(event: PointerEvent) {
  const position = pointerTimelinePosition(event)
  if (!position) return
  hoverPercent.value = position.ratio * 100
  hoverTime.value = position.seconds
  seekTo(position.seconds)
}

function onTimelineDown(event: PointerEvent) {
  if (event.button !== 0 || duration.value <= 0) return
  event.preventDefault()
  dragging.value = true
  activeTimelinePointer = typeof event.pointerId === 'number' ? event.pointerId : null
  const input = timeline.value?.querySelector<HTMLInputElement>('.timeline-input')
  input?.focus({ preventScroll: true })
  seekByPointer(event)
  if (activeTimelinePointer !== null) {
    try { (event.currentTarget as HTMLElement | null)?.setPointerCapture?.(activeTimelinePointer) } catch { /* Ignore capture errors in unsupported browsers. */ }
  }
  showControls()
}

function onTimelineUp(event: PointerEvent) {
  if (!dragging.value) return
  if (activeTimelinePointer !== null && event.pointerId !== undefined && event.pointerId !== activeTimelinePointer) return
  if (event.type === 'pointerup') seekByPointer(event)
  if (activeTimelinePointer !== null) {
    try { (event.currentTarget as HTMLElement | null)?.releasePointerCapture?.(activeTimelinePointer) } catch { /* Ignore release errors. */ }
  }
  activeTimelinePointer = null
  finishSeek()
}

function finishSeek() {
  dragging.value = false
  activeTimelinePointer = null
  hoverTime.value = null
  reportProgress(false, true)
  showControls()
}

function onTimelineMove(event: PointerEvent) {
  const position = pointerTimelinePosition(event)
  if (!position) return
  hoverPercent.value = position.ratio * 100
  hoverTime.value = position.seconds
  if (dragging.value && (activeTimelinePointer === null || event.pointerId === activeTimelinePointer)) {
    seekTo(position.seconds)
    showControls()
  }
}

function changeSpeed(value: number) {
  speed.value = value
  if (video.value) video.value.playbackRate = value
  speedOpen.value = false
  showControls()
  void nextTick(() => (speedFromCompact ? compactButton.value : speedButton.value)?.focus())
}

function toggleSpeed(fromCompact = false) {
  speedFromCompact = fromCompact
  compactOpen.value = false
  speedOpen.value = !speedOpen.value
  showControls()
  if (speedOpen.value) void nextTick(() => {
    const panel = speedPanel.value
    const selected = panel?.querySelector<HTMLButtonElement>('.selected')
    if (!panel || !selected) return
    panel.scrollTop = Math.max(0, selected.offsetTop - panel.clientHeight / 2)
    selected.focus({ preventScroll: true })
  })
}

function closeSpeed(restoreFocus = false) {
  if (!speedOpen.value) return
  speedOpen.value = false
  showControls()
  if (restoreFocus) (speedFromCompact ? compactButton.value : speedButton.value)?.focus()
}

function toggleCompact() {
  if (speedOpen.value) closeSpeed()
  compactOpen.value = !compactOpen.value
  showControls()
  if (compactOpen.value) void nextTick(() => compactPanel.value?.querySelector('button')?.focus())
}

function closeCompact(restoreFocus = false) {
  if (!compactOpen.value) return
  compactOpen.value = false
  showControls()
  if (restoreFocus) compactButton.value?.focus()
}

function syncFullscreen() {
  const doc = document as WebkitDocument
  fullscreen.value = (document.fullscreenElement || doc.webkitFullscreenElement) === root.value
  showControls()
}

function setFallbackFullscreen(active: boolean) {
  if (active === fallbackFullscreen.value) return
  fallbackFullscreen.value = active
  if (active) {
    previousBodyOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
  } else if (previousBodyOverflow !== null) {
    document.body.style.overflow = previousBodyOverflow
    previousBodyOverflow = null
  }
}

async function toggleFullscreen() {
  if (!root.value) return
  const doc = document as WebkitDocument
  if (fallbackFullscreen.value) {
    setFallbackFullscreen(false)
    return
  }
  if (document.fullscreenElement || doc.webkitFullscreenElement) {
    try {
      if (document.exitFullscreen) await document.exitFullscreen()
      else await doc.webkitExitFullscreen?.()
    } catch { /* The browser may already have exited fullscreen. */ }
    return
  }
  try {
    const element = root.value as WebkitElement
    if (element.requestFullscreen) await element.requestFullscreen()
    else if (element.webkitRequestFullscreen) await element.webkitRequestFullscreen()
    else setFallbackFullscreen(true)
  } catch {
    // iOS and embedded browsers may disallow element fullscreen.
    setFallbackFullscreen(true)
  }
  showControls()
}

async function togglePip() {
  const element = video.value
  if (!element || !pipAvailable.value) return
  closeCompact(true)
  try {
    if (document.pictureInPictureElement === element) await document.exitPictureInPicture()
    else await element.requestPictureInPicture()
  } catch { /* The browser can deny PiP, for example before a frame is available. */ }
  showControls()
}

function toggleTheater() {
  closeCompact(true)
  theater.value = !theater.value
  emit('theater')
  showControls()
}

function retry() {
  const element = video.value
  if (!element) return
  pendingStartMs = Math.round(current.value * 1000)
  playAfterLoad = true
  failure.value = false
  starting.value = true
  buffering.value = true
  element.load()
  showControls()
}

function performTap(tap: Tap) {
  if (tap.touch) {
    if (controlsVisible.value && playing.value) hideControls()
    else showControls()
  } else {
    togglePlayback()
  }
}

function onSurfacePointerUp(event: PointerEvent) {
  const down = surfaceDown
  surfaceDown = null
  if (!down || Math.hypot(event.clientX - down.x, event.clientY - down.y) > 12) return
  if (event.button !== 0 || !root.value || failure.value || !props.src) return
  const rect = root.value.getBoundingClientRect()
  if (!rect.width) return
  const x = event.clientX - rect.left
  const side = x < rect.width * 0.38 ? 'left' : x > rect.width * 0.62 ? 'right' : 'center'
  const tap: Tap = { x, side, touch: event.pointerType !== 'mouse' }
  if (tapTimer !== undefined && pendingTap) {
    clearTimeout(tapTimer)
    tapTimer = undefined
    if (pendingTap.side === side && pendingTap.touch === tap.touch) {
      pendingTap = null
      if (side === 'center') {
        if (tap.touch) togglePlayback()
        else void toggleFullscreen()
      } else {
        seekBy(side === 'left' ? -10 : 10)
        skipFeedback.value = side
        if (feedbackTimer !== undefined) clearTimeout(feedbackTimer)
        feedbackTimer = setTimeout(() => { skipFeedback.value = null }, 700)
      }
      return
    }
    performTap(pendingTap)
  }
  pendingTap = tap
  tapTimer = setTimeout(() => {
    if (pendingTap) performTap(pendingTap)
    pendingTap = null
    tapTimer = undefined
  }, 280)
}

function onSurfacePointerDown(event: PointerEvent) {
  if (event.isPrimary && event.button === 0) surfaceDown = { x: event.clientX, y: event.clientY }
}

function onKeydown(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey) return
  const target = event.target as HTMLElement
  if (event.key === 'Escape') {
    if (speedOpen.value) {
      event.preventDefault()
      closeSpeed(true)
    } else if (compactOpen.value) {
      event.preventDefault()
      closeCompact(true)
    } else if (fallbackFullscreen.value) {
      event.preventDefault()
      setFallbackFullscreen(false)
    }
    return
  }
  if (target.matches('input, select, textarea, [contenteditable="true"]')) return
  if (event.code === 'Space' || event.key === ' ') {
    if (target.closest('button')) return
    event.preventDefault()
    togglePlayback()
    return
  }
  const key = event.key.toLowerCase()
  if (!['arrowleft', 'arrowright', 'f', 'm'].includes(key)) return
  event.preventDefault()
  if (key === 'arrowleft') seekBy(-5)
  else if (key === 'arrowright') seekBy(5)
  else if (key === 'f') void toggleFullscreen()
  else toggleMute()
}

function onOutsidePointer(event: PointerEvent) {
  const target = event.target as Node
  if (speedOpen.value && !speedPanel.value?.contains(target) && !speedButton.value?.contains(target) && !compactButton.value?.contains(target)) closeSpeed()
  if (compactOpen.value && !compactPanel.value?.contains(target) && !compactButton.value?.contains(target)) closeCompact()
}

function onFocusOut() {
  // Focus moves between child controls before the next microtask.
  void nextTick(() => {
    if (!root.value?.contains(document.activeElement)) {
      closeSpeed()
      closeCompact()
      showControls()
    }
  })
}

watch(() => props.src, (_src, previousSrc) => {
  if (previousSrc) {
    reportProgress(false, true)
    if (playing.value || starting.value) video.value?.pause()
  }
  playRequest++
  hasStarted = false
  clearHideTimer()
  if (tapTimer !== undefined) clearTimeout(tapTimer)
  if (feedbackTimer !== undefined) clearTimeout(feedbackTimer)
  tapTimer = undefined
  pendingTap = null
  surfaceDown = null
  skipFeedback.value = null
  duration.value = 0
  current.value = 0
  adaptiveRatio.value = null
  buffered.value = []
  playing.value = false
  ended.value = false
  buffering.value = false
  starting.value = false
  failure.value = false
  dragging.value = false
  activeTimelinePointer = null
  hoverTime.value = null
  speedOpen.value = false
  compactOpen.value = false
  pipAvailable.value = false
  inPip.value = false
  visible.value = true
  pendingStartMs = Math.max(0, Number.isFinite(props.startMs) ? props.startMs : 0)
  playAfterLoad = props.autoplay
  lastEmittedMs = -1
  completedSent = false
}, { immediate: true })

watch(() => props.startMs, (startMs) => {
  if (hasStarted) return
  pendingStartMs = Math.max(0, Number.isFinite(startMs) ? startMs : 0)
  if (video.value && duration.value > 0) applyPendingStart(video.value)
})

watch(video, (element) => {
  if (!element) return
  applyVolume(element)
  element.playbackRate = speed.value
}, { flush: 'post' })

onMounted(() => {
  readVolume()
  if (video.value) applyVolume(video.value)
  document.addEventListener('fullscreenchange', syncFullscreen)
  document.addEventListener('webkitfullscreenchange', syncFullscreen)
  document.addEventListener('pointerdown', onOutsidePointer)
})

onBeforeUnmount(() => {
  if (props.src) reportProgress(false, true)
  playRequest++
  if (playing.value || starting.value) video.value?.pause()
  clearHideTimer()
  if (tapTimer !== undefined) clearTimeout(tapTimer)
  if (feedbackTimer !== undefined) clearTimeout(feedbackTimer)
  if (fallbackFullscreen.value) setFallbackFullscreen(false)
  document.removeEventListener('fullscreenchange', syncFullscreen)
  document.removeEventListener('webkitfullscreenchange', syncFullscreen)
  document.removeEventListener('pointerdown', onOutsidePointer)
})
</script>

<template>
  <section
    ref="root"
    class="studio-player"
    :class="{ 'controls-visible': controlsVisible, 'is-playing': playing, 'is-fullscreen': fallbackFullscreen, 'has-adaptive-ratio': adaptiveRatio !== null }"
    :style="adaptiveRatio !== null ? { '--video-aspect-ratio': adaptiveRatio } : undefined"
    :aria-label="title ? `${title}，视频播放器` : '视频播放器'"
    tabindex="0"
    @keydown="onKeydown"
    @pointermove="($event.pointerType === 'mouse') && showControls()"
    @pointerleave="hideControls"
    @focusin="showControls"
    @focusout="onFocusOut"
  >
    <video
      :key="src"
      ref="video"
      class="studio-video"
      :src="src || undefined"
      :poster="poster || undefined"
      :aria-label="title || '视频内容'"
      preload="metadata"
      playsinline
      webkit-playsinline
      @loadedmetadata="onMetadata"
      @resize="updateVideoRatio"
      @durationchange="onDurationChange"
      @timeupdate="onTimeUpdate"
      @progress="isCurrent($event) && updateBuffered()"
      @play="onPlay"
      @playing="onPlaying"
      @pause="onPause"
      @waiting="onWaiting"
      @stalled="onWaiting"
      @canplay="onCanPlay"
      @ended="onEnded"
      @error="onError"
      @volumechange="syncVolume"
      @enterpictureinpicture="inPip = true"
      @leavepictureinpicture="inPip = false"
    />
    <div
      class="surface"
      aria-hidden="true"
      @pointerdown="onSurfacePointerDown"
      @pointerup="onSurfacePointerUp"
      @pointercancel="surfaceDown = null"
      @dblclick.prevent
    />
    <div v-if="title" class="player-title" aria-hidden="true">{{ title }}</div>

    <div v-if="!src" class="center-message" role="status">暂无视频</div>
    <div v-else-if="failure" class="error-panel" role="alert">
      <span>视频加载失败</span>
      <button type="button" class="retry-button" @click="retry"><RotateCcw :size="17" /> 重试</button>
    </div>
    <div v-else-if="buffering || starting" class="loading-indicator" role="status" aria-label="视频加载中">
      <span class="spinner" />
    </div>
    <button
      v-else-if="!playing"
      type="button"
      class="center-play"
      :aria-label="ended ? '重新播放' : '播放视频'"
      @click="togglePlayback"
    >
      <RotateCcw v-if="ended" :size="29" />
      <Play v-else :size="30" fill="currentColor" />
    </button>

    <div v-if="skipFeedback" class="skip-feedback" :class="`skip-${skipFeedback}`" aria-hidden="true">
      <RotateCcw v-if="skipFeedback === 'left'" :size="24" />
      <RotateCw v-else :size="24" />
      <span>{{ skipFeedback === 'left' ? '后退 10 秒' : '快进 10 秒' }}</span>
    </div>

    <div ref="controls" class="player-controls" :class="{ 'controls-hidden': !controlsVisible }">
      <div v-if="speedOpen" ref="speedPanel" class="speed-panel" role="group" aria-label="播放速度">
        <div class="panel-heading">
          <span>播放速度</span>
          <button type="button" class="icon-button panel-close" aria-label="关闭倍速设置" @click="closeSpeed(true)"><X :size="17" /></button>
        </div>
        <button
          v-for="rate in speeds"
          :key="rate"
          type="button"
          class="speed-option"
          :class="{ selected: speed === rate }"
          :aria-pressed="speed === rate"
          @click="changeSpeed(rate)"
        >{{ rate === 1 ? '正常' : `${rate}×` }}</button>
      </div>
      <div v-if="compactOpen" ref="compactPanel" class="speed-panel" role="group" aria-label="更多播放选项">
        <div class="panel-heading">
          <span>播放选项</span>
          <button type="button" class="icon-button panel-close" aria-label="关闭播放选项" @click="closeCompact(true)"><X :size="17" /></button>
        </div>
        <button type="button" class="speed-option" @click="toggleSpeed(true)">播放速度</button>
        <button type="button" class="speed-option" @click="toggleTheater">剧场模式</button>
        <button v-if="pipAvailable" type="button" class="speed-option" @click="togglePip">画中画</button>
      </div>

      <div
        ref="timeline"
        class="timeline"
        @pointerdown="onTimelineDown"
        @pointermove="onTimelineMove"
        @pointerup="onTimelineUp"
        @pointercancel="onTimelineUp"
        @pointerleave="!dragging && (hoverTime = null)"
      >
        <div class="track" aria-hidden="true">
          <span
            v-for="(segment, index) in buffered"
            :key="index"
            class="buffer-segment"
            :style="{ left: `${segment.left}%`, width: `${segment.width}%` }"
          />
          <span class="played-track" :style="{ width: `${progressPercent}%` }" />
          <span class="track-thumb" :style="{ left: `${progressPercent}%` }" />
        </div>
        <span v-if="hoverTime !== null" class="time-bubble" :style="{ left: `clamp(24px, ${hoverPercent}%, calc(100% - 24px))` }" aria-hidden="true">{{ formatTime(hoverTime) }}</span>
        <input
          class="timeline-input"
          type="range"
          min="0"
          :max="duration || 1"
          step="0.1"
          :value="current"
          :disabled="duration <= 0"
          aria-label="播放进度"
          :aria-valuetext="timeLabel"
          @input="onSeekInput"
          @change="onSeekInput"
          @blur="dragging && finishSeek()"
        />
      </div>

      <div class="control-row">
        <div class="control-group primary-controls">
          <button v-if="hasPrev" type="button" class="icon-button" data-tip="上一集" aria-label="上一集" @click="emit('prev')"><SkipBack :size="20" fill="currentColor" /></button>
          <button type="button" class="icon-button play-control" :data-tip="playing ? '暂停（空格）' : '播放（空格）'" :aria-label="playing ? '暂停' : '播放'" :disabled="!src || failure" @click="togglePlayback">
            <Pause v-if="playing" :size="23" fill="currentColor" />
            <Play v-else :size="23" fill="currentColor" />
          </button>
          <button v-if="hasNext" type="button" class="icon-button" data-tip="下一集" aria-label="下一集" @click="emit('next')"><SkipForward :size="20" fill="currentColor" /></button>
          <div class="volume-control">
            <button type="button" class="icon-button" :data-tip="effectiveVolume ? '静音（M）' : '取消静音（M）'" :aria-label="effectiveVolume ? '静音' : '取消静音'" @click="toggleMute">
              <VolumeX v-if="effectiveVolume === 0" :size="21" />
              <Volume1 v-else-if="effectiveVolume < 0.5" :size="21" />
              <Volume2 v-else :size="21" />
            </button>
            <input class="volume-input" type="range" min="0" max="1" step="0.05" :value="effectiveVolume" aria-label="音量" @input="setVolume(Number(($event.target as HTMLInputElement).value))" />
          </div>
          <span class="time-label" :aria-label="timeLabel">{{ formatTime(current) }}<span class="time-total"> / {{ formatTime(duration) }}</span></span>
        </div>
        <div class="control-group secondary-controls">
          <button ref="speedButton" type="button" class="text-button wide-option" aria-label="播放速度" :aria-expanded="speedOpen" @click="toggleSpeed()">{{ speed === 1 ? '倍速' : `${speed}×` }}</button>
          <button v-if="pipAvailable" type="button" class="icon-button wide-option" data-tip="画中画" aria-label="画中画" :aria-pressed="inPip" @click="togglePip"><PictureInPicture :size="21" /></button>
          <button type="button" class="icon-button wide-option" data-tip="剧场模式" aria-label="剧场模式" :aria-pressed="theater" @click="toggleTheater"><RectangleHorizontal :size="22" /></button>
          <button ref="compactButton" type="button" class="icon-button compact-menu-button" aria-label="更多播放选项" :aria-expanded="compactOpen || (speedOpen && speedFromCompact)" @click="toggleCompact"><MoreHorizontal :size="22" /></button>
          <button type="button" class="icon-button" :data-tip="fullscreen || fallbackFullscreen ? '退出全屏' : '全屏（F）'" :aria-label="fullscreen || fallbackFullscreen ? '退出全屏' : '全屏'" @click="toggleFullscreen">
            <Minimize v-if="fullscreen || fallbackFullscreen" :size="22" />
            <Maximize v-else :size="22" />
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.studio-player {
  --accent: #ff695e;
  container-type: inline-size;
  position: relative;
  isolation: isolate;
  width: 100%;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  background: #101114;
  color: #fff;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}
.studio-player:focus { outline: none; }
.studio-player:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.studio-video, .surface { position: absolute; inset: 0; width: 100%; height: 100%; }
.studio-video { object-fit: contain; background: #101114; }
.surface { z-index: 1; touch-action: manipulation; }
.is-playing:not(.controls-visible) .surface { cursor: none; }
.player-title {
  position: absolute;
  z-index: 2;
  inset: 0 0 auto;
  padding: 22px 24px 38px;
  overflow: hidden;
  color: #fff;
  font-size: clamp(14px, 2vw, 20px);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: linear-gradient(180deg, #0009, transparent);
  pointer-events: none;
  transition: opacity .2s ease;
}
.is-playing:not(.controls-visible) .player-title { opacity: 0; }
.center-play, .loading-indicator, .error-panel, .center-message {
  position: absolute;
  z-index: 3;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
}
.center-play {
  display: grid;
  place-items: center;
  width: 68px;
  height: 68px;
  border: 1px solid #ffffff50;
  border-radius: 50%;
  background: #15171bb5;
  color: #fff;
  cursor: pointer;
  backdrop-filter: blur(8px);
  transition: background .18s ease, transform .18s ease;
}
.center-play:hover { background: #303137dd; transform: translate(-50%, -50%) scale(1.06); }
.center-play svg { margin-left: 2px; }
.loading-indicator { pointer-events: none; }
.spinner {
  display: block;
  width: 39px;
  height: 39px;
  border: 3px solid #ffffff38;
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin .75s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }
.error-panel, .center-message { color: #f4f4f5; text-align: center; white-space: nowrap; }
.error-panel { display: grid; justify-items: center; gap: 14px; font-size: 15px; }
.retry-button {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 9px 16px;
  border: 1px solid #ffffff47;
  border-radius: 8px;
  background: #ffffff1c;
  color: #fff;
  cursor: pointer;
}
.skip-feedback {
  position: absolute;
  z-index: 3;
  top: 50%;
  display: grid;
  justify-items: center;
  gap: 5px;
  padding: 15px;
  border-radius: 50%;
  background: #0009;
  font-size: 12px;
  pointer-events: none;
  transform: translate(-50%, -50%);
}
.skip-left { left: 22%; }
.skip-right { left: 78%; }
.player-controls {
  position: absolute;
  z-index: 4;
  inset: auto 0 0;
  padding: 35px 16px max(12px, env(safe-area-inset-bottom));
  background: linear-gradient(0deg, #050609e8 0%, #050609a8 43%, transparent 100%);
  opacity: 1;
  pointer-events: none;
  transition: opacity .2s ease;
}
.player-controls.controls-hidden { opacity: 0; pointer-events: none; }
.player-controls .timeline, .player-controls .control-row, .player-controls .speed-panel { pointer-events: auto; }
.player-controls.controls-hidden .timeline, .player-controls.controls-hidden .control-row { pointer-events: none; }
.timeline { position: relative; height: 24px; display: flex; align-items: center; cursor: pointer; touch-action: none; }
.track { position: relative; width: 100%; height: 4px; border-radius: 5px; background: #ffffff42; }
.buffer-segment, .played-track, .track-thumb { position: absolute; display: block; }
.buffer-segment { top: 0; height: 100%; background: #ffffff69; border-radius: inherit; }
.played-track { top: 0; left: 0; height: 100%; border-radius: inherit; background: var(--accent); }
.track-thumb {
  top: 50%;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 1px 4px #0005;
  transform: translate(-50%, -50%);
  transition: width .12s ease, height .12s ease;
}
.timeline:hover .track-thumb, .timeline:focus-within .track-thumb { width: 15px; height: 15px; }
.timeline-input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  opacity: 0;
  cursor: pointer;
  touch-action: none;
}
.timeline:focus-within .track { outline: 2px solid #fff; outline-offset: 4px; }
.time-bubble {
  position: absolute;
  bottom: calc(100% + 3px);
  padding: 4px 7px;
  border-radius: 5px;
  background: #17191ded;
  color: #fff;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  pointer-events: none;
  transform: translateX(-50%);
}
.control-row, .control-group, .volume-control { display: flex; align-items: center; }
.control-row { justify-content: space-between; gap: 8px; min-height: 40px; }
.control-group { gap: 5px; }
.icon-button, .text-button, .speed-option {
  border: 0;
  background: transparent;
  color: #fff;
  font: inherit;
  cursor: pointer;
}
.icon-button {
  position: relative;
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 38px;
  height: 38px;
  padding: 0;
  border-radius: 8px;
}
.icon-button:hover, .text-button:hover, .panel-close:hover { background: #ffffff24; }
.icon-button:disabled { opacity: .45; cursor: default; }
.icon-button[data-tip]::after {
  position: absolute;
  bottom: calc(100% + 5px);
  left: 50%;
  z-index: 5;
  padding: 5px 8px;
  border-radius: 5px;
  background: #202227f5;
  color: #fff;
  content: attr(data-tip);
  font-size: 12px;
  font-weight: 400;
  white-space: nowrap;
  opacity: 0;
  pointer-events: none;
  transform: translateX(-50%);
}
.icon-button[data-tip]:hover::after, .icon-button[data-tip]:focus-visible::after { opacity: 1; }
.volume-control { gap: 1px; }
.volume-input {
  width: 65px;
  height: 16px;
  margin: 0 5px 0 0;
  accent-color: #fff;
  cursor: pointer;
}
.time-label { margin-left: 5px; font-size: 13px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.time-label span { color: #ffffffa0; }
.text-button { min-width: 39px; height: 38px; padding: 0 8px; border-radius: 8px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.compact-menu-button { display: none; }
.speed-panel {
  position: absolute;
  right: 16px;
  bottom: 76px;
  width: 142px;
  max-height: 190px;
  max-height: min(280px, max(54px, calc(56.25vw - 80px)));
  max-height: min(280px, max(54px, calc(56.25cqw - 80px)));
  overflow-y: auto;
  padding: 8px;
  border: 1px solid #ffffff24;
  border-radius: 12px;
  background: #202227f5;
  box-shadow: 0 8px 24px #0006;
  backdrop-filter: blur(12px);
}
.panel-heading { display: flex; align-items: center; justify-content: space-between; padding-left: 8px; color: #ffffffad; font-size: 12px; }
.panel-close { width: 28px; height: 28px; }
.speed-option { display: block; width: 100%; padding: 7px 10px; border-radius: 6px; text-align: left; font-size: 13px; }
.speed-option:hover { background: #ffffff19; }
.speed-option.selected { color: var(--accent); background: #ff695e20; font-weight: 600; }
.studio-player button:focus-visible, .volume-input:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
@media (max-width: 767px) and (orientation: portrait) {
  .studio-player.has-adaptive-ratio {
    aspect-ratio: var(--video-aspect-ratio);
    max-height: 70vh;
    max-height: 70dvh;
  }
}
.studio-player:fullscreen, .studio-player:-webkit-full-screen, .studio-player.is-fullscreen {
  width: 100%;
  height: 100%;
  max-height: none;
  aspect-ratio: auto;
  background: #000;
}
.studio-player.is-fullscreen { position: fixed; inset: 0; z-index: 2147483647; height: 100dvh; }
.studio-player:fullscreen .speed-panel, .studio-player.is-fullscreen .speed-panel { max-height: min(280px, 65dvh); }
@media (pointer: coarse), (max-width: 600px) {
  .player-title { padding: 14px 14px 28px; }
  .player-controls { padding: 28px max(8px, env(safe-area-inset-right)) max(5px, env(safe-area-inset-bottom)) max(8px, env(safe-area-inset-left)); }
  .control-row { gap: 2px; }
  .control-group { gap: 0; }
  .icon-button { width: 42px; height: 44px; }
  .text-button { height: 44px; padding: 0 5px; }
  .volume-input, .icon-button[data-tip]::after { display: none; }
  .timeline { height: 30px; }
  .track-thumb { width: 14px; height: 14px; }
  .time-label { margin-left: 2px; font-size: 11px; }
  .center-play { width: 56px; height: 56px; }
  .speed-panel { right: 8px; bottom: 72px; }
}
@container (max-width: 540px) {
  .volume-control { position: relative; }
  .volume-input {
    position: absolute;
    bottom: 100%;
    left: 50%;
    margin: 0;
    opacity: 0;
    pointer-events: none;
    transform: translateX(-50%);
  }
  .volume-control:hover .volume-input, .volume-control:focus-within .volume-input {
    opacity: 1;
    pointer-events: auto;
  }
}
@container (max-width: 460px) {
  .wide-option { display: none; }
  .compact-menu-button { display: grid; }
}
@container (max-width: 380px) {
  .icon-button { width: 40px; }
  .panel-close { width: 28px; }
  .time-label { font-size: 11px; }
  .time-total { display: none; }
}
@supports not (container-type: inline-size) {
  @media (max-width: 460px) {
    .wide-option { display: none; }
    .compact-menu-button { display: grid; }
  }
  @media (max-width: 380px) {
    .icon-button { width: 40px; }
    .panel-close { width: 28px; }
    .time-label { font-size: 11px; }
    .time-total { display: none; }
  }
}
@media (max-height: 460px) and (orientation: landscape) {
  .speed-panel { bottom: 65px; max-height: calc(100% - 75px); overflow-y: auto; }
  .player-title { padding-top: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: .01ms !important; animation-duration: 1.5s !important; }
}
</style>
