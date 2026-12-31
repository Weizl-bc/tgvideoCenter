import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import StudioPlayer from './StudioPlayer.vue'

type PlayerProps = {
  src: string
  poster?: string
  title?: string
  startMs?: number
  autoplay?: boolean
  hasNext?: boolean
  hasPrev?: boolean
}

const unmounts: Array<() => void> = []

function mountPlayer(props: Partial<PlayerProps> = {}) {
  const wrapper = mount(StudioPlayer, {
    props: { src: '/media/episode.mp4', ...props },
    attachTo: document.body,
  })
  unmounts.push(() => wrapper.unmount())
  return wrapper
}

function mediaMetadata(element: HTMLVideoElement, duration = 120, ranges: Array<[number, number]> = []) {
  Object.defineProperty(element, 'duration', { configurable: true, value: duration })
  Object.defineProperty(element, 'buffered', {
    configurable: true,
    value: {
      length: ranges.length,
      start: (index: number) => ranges[index][0],
      end: (index: number) => ranges[index][1],
    },
  })
  element.dispatchEvent(new Event('loadedmetadata'))
}

function videoDimensions(element: HTMLVideoElement, width: number, height: number) {
  Object.defineProperties(element, {
    videoWidth: { configurable: true, value: width },
    videoHeight: { configurable: true, value: height },
  })
}

function playerRatio(element: Element) {
  return (element as HTMLElement).style.getPropertyValue('--video-aspect-ratio')
}

function pointer(element: Element, type: string, x: number, y: number, pointerType = 'touch') {
  const event = new MouseEvent(type, { bubbles: true, button: 0, clientX: x, clientY: y })
  Object.defineProperties(event, {
    pointerType: { value: pointerType },
    isPrimary: { value: true },
  })
  element.dispatchEvent(event)
}

beforeEach(() => {
  localStorage.clear()
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(function (this: HTMLMediaElement) {
    this.dispatchEvent(new Event('pause'))
  })
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {})
})

afterEach(() => {
  for (const unmount of unmounts.splice(0)) unmount()
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('StudioPlayer', () => {
  it('updates portrait and near-square ratios from metadata and resize events', async () => {
    const wrapper = mountPlayer({ src: '/synthetic/portrait' })
    const media = wrapper.get('video').element as HTMLVideoElement
    expect(wrapper.classes()).not.toContain('has-adaptive-ratio')
    expect(playerRatio(wrapper.element)).toBe('')

    videoDimensions(media, 1080, 1920)
    mediaMetadata(media)
    await wrapper.vm.$nextTick()
    expect(wrapper.classes()).toContain('has-adaptive-ratio')
    expect(playerRatio(wrapper.element)).toBe('0.5625')

    videoDimensions(media, 1200, 1000)
    media.dispatchEvent(new Event('resize'))
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('1.2')

    videoDimensions(media, 1920, 1080)
    media.dispatchEvent(new Event('resize'))
    await wrapper.vm.$nextTick()
    expect(wrapper.classes()).not.toContain('has-adaptive-ratio')
    expect(playerRatio(wrapper.element)).toBe('')

    videoDimensions(media, 1000, 1000)
    media.dispatchEvent(new Event('resize'))
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('1')
    videoDimensions(media, 0, 0)
    media.dispatchEvent(new Event('resize'))
    await wrapper.vm.$nextTick()
    expect(wrapper.classes()).not.toContain('has-adaptive-ratio')
    expect(playerRatio(wrapper.element)).toBe('')
  })

  it('resets the ratio on source changes and ignores old video events', async () => {
    const wrapper = mountPlayer({ src: '/synthetic/first' })
    const first = wrapper.get('video').element as HTMLVideoElement
    videoDimensions(first, 720, 1280)
    mediaMetadata(first)
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('0.5625')

    await wrapper.setProps({ src: '/synthetic/second' })
    const second = wrapper.get('video').element as HTMLVideoElement
    expect(second).not.toBe(first)
    expect(wrapper.classes()).not.toContain('has-adaptive-ratio')
    expect(playerRatio(wrapper.element)).toBe('')
    videoDimensions(first, 1000, 1000)
    first.dispatchEvent(new Event('resize'))
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('')

    videoDimensions(second, 1000, 1000)
    mediaMetadata(second)
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('1')
    videoDimensions(first, 720, 1280)
    first.dispatchEvent(new Event('loadedmetadata'))
    await wrapper.vm.$nextTick()
    expect(playerRatio(wrapper.element)).toBe('1')
  })

  it('keeps the video ratio through theater and fallback fullscreen controls', async () => {
    const wrapper = mountPlayer({ src: '/synthetic/portrait' })
    const media = wrapper.get('video').element as HTMLVideoElement
    videoDimensions(media, 1080, 1920)
    mediaMetadata(media)
    await wrapper.vm.$nextTick()
    await wrapper.get('[aria-label="剧场模式"]').trigger('click')
    expect(wrapper.emitted('theater')).toHaveLength(1)
    expect(playerRatio(wrapper.element)).toBe('0.5625')

    await wrapper.get('[aria-label="全屏"]').trigger('click')
    expect(wrapper.classes()).toContain('is-fullscreen')
    expect(playerRatio(wrapper.element)).toBe('0.5625')
    await wrapper.trigger('keydown', { key: 'Escape' })
    expect(wrapper.classes()).not.toContain('is-fullscreen')
    expect(playerRatio(wrapper.element)).toBe('0.5625')
  })

  it('uses the direct URL and inline metadata preload without native controls, then restores the offset', async () => {
    const wrapper = mountPlayer({ poster: '/poster.jpg', title: '第 1 集', startMs: 12500, autoplay: true })
    const media = wrapper.get('video').element as HTMLVideoElement
    expect(media.getAttribute('src')).toBe('/media/episode.mp4')
    expect(media.getAttribute('poster')).toBe('/poster.jpg')
    expect(media.getAttribute('preload')).toBe('metadata')
    expect(media.hasAttribute('playsinline')).toBe(true)
    expect(media.hasAttribute('controls')).toBe(false)
    mediaMetadata(media, 120, [[0, 20], [40, 50]])
    await wrapper.vm.$nextTick()
    expect(media.currentTime).toBe(12.5)
    expect(media.play).toHaveBeenCalledOnce()
    expect(wrapper.findAll('.buffer-segment')).toHaveLength(2)
    expect(wrapper.get('.buffer-segment').attributes('style')).toContain('width: 16.666')
  })

  it('reports progress, seeks with the keyboard, and reports completion once', async () => {
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    media.dispatchEvent(new Event('play'))
    media.currentTime = 10
    media.dispatchEvent(new Event('timeupdate'))
    expect(wrapper.emitted('progress')).toEqual([[10000, false]])
    await wrapper.trigger('keydown', { key: 'ArrowRight' })
    expect(media.currentTime).toBe(15)
    expect(wrapper.emitted('progress')?.at(-1)).toEqual([15000, false])
    media.dispatchEvent(new Event('ended'))
    media.dispatchEvent(new Event('ended'))
    expect(wrapper.emitted('progress')?.filter((entry) => entry[1] === true)).toEqual([[120000, true]])
    await wrapper.vm.$nextTick()
    await wrapper.get('[aria-label="重新播放"]').trigger('click')
    expect(media.currentTime).toBe(0)
    expect(media.play).toHaveBeenCalledOnce()
  })

  it('seeks from the timeline and supports pause, speed and navigation controls', async () => {
    const wrapper = mountPlayer({ hasNext: true, hasPrev: true })
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    await wrapper.trigger('keydown', { key: ' ', code: 'Space' })
    expect(media.play).toHaveBeenCalledOnce()
    media.dispatchEvent(new Event('play'))
    const slider = wrapper.get('[aria-label="播放进度"]')
    await slider.setValue('60')
    expect(media.currentTime).toBe(60)
    expect(wrapper.emitted('progress')?.at(-1)).toEqual([60000, false])
    await wrapper.get('[aria-label="播放速度"]').trigger('click')
    await wrapper.findAll('.speed-option')[3].trigger('click')
    expect(media.playbackRate).toBe(1.25)
    await wrapper.get('[aria-label="上一集"]').trigger('click')
    await wrapper.get('[aria-label="下一集"]').trigger('click')
    await wrapper.get('[aria-label="剧场模式"]').trigger('click')
    expect(wrapper.emitted('prev')).toHaveLength(1)
    expect(wrapper.emitted('next')).toHaveLength(1)
    expect(wrapper.emitted('theater')).toHaveLength(1)
    await wrapper.trigger('keydown', { key: ' ', code: 'Space' })
    expect(media.pause).toHaveBeenCalledOnce()
  })

  it('remembers mute and volume across instances and supports the M shortcut', async () => {
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    await wrapper.get('[aria-label="音量"]').setValue('0.35')
    expect(media.volume).toBeCloseTo(0.35)
    await wrapper.trigger('keydown', { key: 'm' })
    expect(media.muted).toBe(true)
    expect(JSON.parse(localStorage.getItem('studio-player.volume.v1') || '{}').muted).toBe(true)
    const second = mountPlayer()
    await second.vm.$nextTick()
    const secondMedia = second.get('video').element as HTMLVideoElement
    expect(second.get('.volume-control button').attributes('aria-label')).toBe('取消静音')
    expect(JSON.parse(localStorage.getItem('studio-player.volume.v1') || '{}').muted).toBe(true)
    expect(secondMedia.muted).toBe(true)
    expect(secondMedia.volume).toBeCloseTo(0.35)
    await second.get('[aria-label="取消静音"]').trigger('click')
    expect(secondMedia.muted).toBe(false)
  })

  it('shows buffering, emits errors, retries at the previous position, and resumes', async () => {
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    media.dispatchEvent(new Event('play'))
    media.currentTime = 32
    media.dispatchEvent(new Event('timeupdate'))
    media.dispatchEvent(new Event('waiting'))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[aria-label="视频加载中"]').exists()).toBe(true)
    media.dispatchEvent(new Event('playing'))
    media.dispatchEvent(new Event('error'))
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('error')).toHaveLength(1)
    expect(wrapper.get('[role="alert"]').text()).toContain('视频加载失败')
    await wrapper.get('.retry-button').trigger('click')
    expect(media.load).toHaveBeenCalledOnce()
    media.currentTime = 0
    mediaMetadata(media)
    expect(media.currentTime).toBe(32)
    expect(media.play).toHaveBeenCalledOnce()
  })

  it('keeps a play button after browser autoplay rejection and resets on source changes', async () => {
    vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValueOnce(new DOMException('Autoplay denied', 'NotAllowedError'))
    const wrapper = mountPlayer({ autoplay: true, startMs: 9000 })
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    await Promise.resolve()
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[aria-label="播放视频"]').exists()).toBe(true)
    expect(wrapper.emitted('error')).toBeUndefined()
    await wrapper.setProps({ src: '/media/next.mp4', startMs: 3000, autoplay: false })
    const nextMedia = wrapper.get('video').element as HTMLVideoElement
    expect(nextMedia).not.toBe(media)
    expect(nextMedia.getAttribute('src')).toBe('/media/next.mp4')
    mediaMetadata(nextMedia)
    expect(nextMedia.currentTime).toBe(3)
  })

  it('offers a retry when playback itself rejects for an unsupported source', async () => {
    vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValueOnce(new DOMException('Unsupported', 'NotSupportedError'))
    const wrapper = mountPlayer({ autoplay: true })
    mediaMetadata(wrapper.get('video').element as HTMLVideoElement)
    await Promise.resolve()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('error')).toHaveLength(1)
    expect(wrapper.find('.retry-button').exists()).toBe(true)
  })

  it('retries a deferred resume position and ignores later progress feedback as a new start', async () => {
    const wrapper = mountPlayer({ startMs: 18000 })
    const media = wrapper.get('video').element as HTMLVideoElement
    let time = 0
    let canSeek = false
    Object.defineProperty(media, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => {
        if (!canSeek) throw new Error('Seek unavailable')
        time = value
      },
    })
    mediaMetadata(media)
    expect(time).toBe(0)
    canSeek = true
    media.dispatchEvent(new Event('canplay'))
    expect(time).toBe(18)
    media.dispatchEvent(new Event('play'))
    await wrapper.setProps({ startMs: 25000 })
    expect(time).toBe(18)
  })

  it('previews the timeline and leaves slider keyboard events to the slider', async () => {
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    const timeline = wrapper.get('.timeline').element
    vi.spyOn(timeline, 'getBoundingClientRect').mockReturnValue({
      x: 10, y: 0, left: 10, top: 0, right: 210, bottom: 24, width: 200, height: 24, toJSON: () => ({}),
    })
    pointer(timeline, 'pointermove', 110, 10, 'mouse')
    await wrapper.vm.$nextTick()
    expect(wrapper.get('.time-bubble').text()).toBe('1:00')
    await wrapper.get('[aria-label="播放进度"]').trigger('keydown', { key: 'ArrowRight' })
    expect(media.currentTime).toBe(0)
  })

  it('seeks immediately on timeline pointer click and drag without relying on native range events', async () => {
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media, 100)
    const timeline = wrapper.get('.timeline').element
    vi.spyOn(timeline, 'getBoundingClientRect').mockReturnValue({
      x: 10, y: 0, left: 10, top: 0, right: 210, bottom: 24, width: 200, height: 24, toJSON: () => ({}),
    })
    pointer(timeline, 'pointerdown', 60, 12, 'mouse')
    expect(media.currentTime).toBeCloseTo(25)
    pointer(timeline, 'pointermove', 160, 12, 'mouse')
    expect(media.currentTime).toBeCloseTo(75)
    pointer(timeline, 'pointerup', 160, 12, 'mouse')
    expect(media.currentTime).toBeCloseTo(75)
    expect(wrapper.emitted('progress')?.at(-1)).toEqual([75000, false])
  })

  it('uses element fullscreen when available and closes the speed panel with Escape', async () => {
    const wrapper = mountPlayer()
    const request = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(wrapper.element, 'requestFullscreen', { configurable: true, value: request })
    await wrapper.get('[aria-label="全屏"]').trigger('click')
    expect(request).toHaveBeenCalledOnce()
    await wrapper.get('[aria-label="播放速度"]').trigger('click')
    expect(wrapper.find('[role="group"][aria-label="播放速度"]').exists()).toBe(true)
    await wrapper.trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('[role="group"][aria-label="播放速度"]').exists()).toBe(false)
  })

  it('falls back to viewport fullscreen and exits with Escape when element fullscreen is unavailable', async () => {
    const wrapper = mountPlayer()
    await wrapper.get('[aria-label="全屏"]').trigger('click')
    expect(wrapper.classes()).toContain('is-fullscreen')
    expect(document.body.style.overflow).toBe('hidden')
    await wrapper.trigger('keydown', { key: 'Escape' })
    expect(wrapper.classes()).not.toContain('is-fullscreen')
    expect(document.body.style.overflow).toBe('')
  })

  it('supports double tap seeking and auto-hides controls during playback', async () => {
    vi.useFakeTimers()
    const wrapper = mountPlayer()
    const media = wrapper.get('video').element as HTMLVideoElement
    mediaMetadata(media)
    media.currentTime = 30
    media.dispatchEvent(new Event('timeupdate'))
    media.dispatchEvent(new Event('play'))
    vi.spyOn(wrapper.element, 'getBoundingClientRect').mockReturnValue({
      x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 225, width: 400, height: 225, toJSON: () => ({}),
    })
    const surface = wrapper.get('.surface').element
    pointer(surface, 'pointerdown', 100, 100)
    pointer(surface, 'pointerup', 180, 100)
    expect(media.currentTime).toBe(30)
    pointer(surface, 'pointerdown', 350, 100)
    pointer(surface, 'pointerup', 350, 100)
    pointer(surface, 'pointerdown', 350, 100)
    pointer(surface, 'pointerup', 350, 100)
    expect(media.currentTime).toBe(40)
    await wrapper.vm.$nextTick()
    expect(wrapper.get('.skip-feedback').text()).toContain('快进 10 秒')
    vi.advanceTimersByTime(3000)
    await wrapper.vm.$nextTick()
    expect(wrapper.get('.player-controls').classes()).toContain('controls-hidden')
  })

  it('handles picture-in-picture only when the browser supports it', async () => {
    const original = Object.getOwnPropertyDescriptor(document, 'pictureInPictureEnabled')
    Object.defineProperty(document, 'pictureInPictureEnabled', { configurable: true, value: true })
    try {
      const wrapper = mountPlayer()
      const media = wrapper.get('video').element as HTMLVideoElement
      const request = vi.fn().mockResolvedValue({})
      Object.defineProperty(media, 'requestPictureInPicture', { configurable: true, value: request })
      mediaMetadata(media)
      await wrapper.vm.$nextTick()
      await wrapper.get('[aria-label="画中画"]').trigger('click')
      expect(request).toHaveBeenCalledOnce()
    } finally {
      if (original) Object.defineProperty(document, 'pictureInPictureEnabled', original)
      else Reflect.deleteProperty(document, 'pictureInPictureEnabled')
    }
  })
})
