import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { h } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import type { Media, MediaDetail } from '../types'
import CoverImage from '../components/CoverImage.vue'
import PhotoViewer from '../components/PhotoViewer.vue'
import LibraryView from './LibraryView.vue'
import WatchView from './WatchView.vue'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('../api', async importOriginal => ({
  ...await importOriginal<typeof import('../api')>(),
  get: mocks.get,
  post: mocks.post,
}))
vi.mock('../store', () => ({
  useSite: () => ({ state: null, positions: {}, notify: vi.fn() }),
}))

class SyntheticObserver {
  static instances: SyntheticObserver[] = []
  observe = vi.fn()
  disconnect = vi.fn()
  constructor(private callback: IntersectionObserverCallback) {
    SyntheticObserver.instances.push(this)
  }
  intersect() {
    this.callback([{ isIntersecting: true } as IntersectionObserverEntry], this as unknown as IntersectionObserver)
  }
}

function video(id: string, overrides: Partial<MediaDetail> = {}): MediaDetail {
  return {
    id, kind: 'video', title: '合成视频 ' + id, caption: '', bytes: 100,
    date: null, durationMs: 120000, width: null, height: null, codec: null,
    version: 'v1', positionMs: 0, completed: false, versions: 1,
    cover: '/synthetic/cover/' + id, related: [], previousId: null, nextId: null,
    ...overrides,
  }
}

let details: Record<string, MediaDetail>
let listed: Media[]
const unmounts: Array<() => void> = []

async function openRoute(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/videos', component: LibraryView, props: { kind: 'video' } },
      { path: '/watch/:id', component: WatchView },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount({ render: () => h(RouterView) }, { global: { plugins: [router] } })
  unmounts.push(() => wrapper.unmount())
  await flushPromises()
  return { wrapper, router }
}

function metadata(element: HTMLVideoElement) {
  Object.defineProperty(element, 'duration', { configurable: true, value: 120 })
  element.dispatchEvent(new Event('loadedmetadata'))
}

beforeEach(() => {
  details = {
    a: video('a', { positionMs: 12500, nextId: 'b' }),
    b: video('b', { positionMs: 31000, previousId: 'a', nextId: 'c' }),
    c: video('c', { previousId: 'b' }),
  }
  listed = [details.a, details.b, details.c]
  mocks.get.mockReset().mockImplementation(async (path: string) => {
    const url = new URL(path, 'http://synthetic.test')
    if (url.pathname === '/library') return { items: listed, total: listed.length, page: 1, pageSize: 24 }
    const id = url.pathname.split('/')[2]
    if (url.pathname.startsWith('/media/') && details[id]) return details[id]
    throw new Error('未知合成请求')
  })
  mocks.post.mockReset().mockResolvedValue({})
  SyntheticObserver.instances = []
  vi.stubGlobal('IntersectionObserver', SyntheticObserver)
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('合成封面不可用')))
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
  localStorage.clear()
})

afterEach(() => {
  for (const unmount of unmounts.splice(0)) unmount()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('视频播放与推荐', () => {
  it('从视频库播放并续播，切换上下条时独立自动播放和恢复进度', async () => {
    const { wrapper, router } = await openRoute('/videos')
    await wrapper.get('.featured-video').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.play).toBe('1')
    const first = wrapper.get('video').element as HTMLVideoElement
    metadata(first)
    expect(first.currentTime).toBe(12.5)
    expect(first.play).toHaveBeenCalledTimes(1)

    await wrapper.get('.episode-nav button:last-child').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.params.id).toBe('b')
    const second = wrapper.get('video').element as HTMLVideoElement
    metadata(second)
    expect(second.currentTime).toBe(31)
    expect(second.play).toHaveBeenCalledTimes(2)

    await wrapper.get('.episode-nav button:first-child').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.params.id).toBe('a')
    const previous = wrapper.get('video').element as HTMLVideoElement
    metadata(previous)
    expect(previous.currentTime).toBe(12.5)
    expect(previous.play).toHaveBeenCalledTimes(3)
  })

  it('直接进入无播放意图的页面时只恢复进度，切换仍可播放', async () => {
    const { wrapper } = await openRoute('/watch/a')
    const first = wrapper.get('video').element as HTMLVideoElement
    metadata(first)
    expect(first.currentTime).toBe(12.5)
    expect(first.play).not.toHaveBeenCalled()
    await wrapper.get('.episode-nav button:last-child').trigger('click')
    await flushPromises()
    const second = wrapper.get('video').element as HTMLVideoElement
    metadata(second)
    expect(second.currentTime).toBe(31)
    expect(second.play).toHaveBeenCalledOnce()
  })

  it('无同组媒体时优先下一条，去重并最多展示八个其他视频', async () => {
    const others = Array.from({ length: 12 }, (_, index) => video('other-' + index))
    listed = [details.a, others[0], others[0], video('photo', { kind: 'photo' }), ...others.slice(1)]
    const { wrapper, router } = await openRoute('/watch/a?play=1')
    const items = wrapper.findAll('.related-item')
    expect(wrapper.get('.related-heading h2').text()).toBe('接下来播放')
    expect(items).toHaveLength(8)
    expect(items[0].text()).toContain('合成视频 b')
    expect(new Set(items.map(item => item.text())).size).toBe(8)
    expect(items.every(item => !item.text().includes('合成视频 a'))).toBe(true)
    await items[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.params.id).toBe('b')
  })

  it('有同组媒体时保留同组列表，没有其他视频时保留更多视频栏', async () => {
    details.a.related = [details.a, details.b, details.b]
    const grouped = await openRoute('/watch/a')
    expect(grouped.wrapper.get('.related-heading h2').text()).toBe('相关推荐')
    expect(grouped.wrapper.findAll('.related-item')).toHaveLength(1)
    expect(mocks.get.mock.calls.some(([path]) => String(path).startsWith('/library?'))).toBe(false)
    unmounts.pop()?.()

    details.a.related = []
    details.a.nextId = null
    listed = [details.a]
    const empty = await openRoute('/watch/a')
    expect(empty.wrapper.get('.related-heading h2').text()).toBe('更多视频')
    expect(empty.wrapper.get('.related-empty').text()).toBe('暂无更多视频')
  })

  it('封面进入可视区域后才请求', async () => {
    const wrapper = mount(CoverImage, { props: { src: '/synthetic/cover/a', kind: 'video' } })
    unmounts.push(() => wrapper.unmount())
    expect(fetch).not.toHaveBeenCalled()
    expect(SyntheticObserver.instances[0].observe).toHaveBeenCalledOnce()
    SyntheticObserver.instances[0].intersect()
    await flushPromises()
    expect(fetch).toHaveBeenCalledOnce()
    expect(fetch).toHaveBeenCalledWith('/synthetic/cover/a', expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(SyntheticObserver.instances[0].disconnect).toHaveBeenCalled()
  })

  it('在视频和图片详情页展示对应消息组名称', async () => {
    details.a.groupTitle = '海边合集'
    const watch = await openRoute('/watch/a')
    expect(watch.wrapper.get('.group-message').text()).toContain('海边合集')
    unmounts.pop()?.()

    details.p = video('p', { kind: 'photo', title: 'p1.jpg', groupTitle: '海边合集' })
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/photos', component: { template: '<div />' } }] })
    await router.push('/photos')
    await router.isReady()
    const viewer = mount(PhotoViewer, {
      attachTo: document.body,
      props: { initialId: 'p', listQuery: {} },
      global: { plugins: [router] },
    })
    unmounts.push(() => viewer.unmount())
    await flushPromises()
    expect(document.body.textContent).toContain('所属消息组：海边合集')
  })
})
