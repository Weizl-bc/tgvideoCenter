import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Message } from '../types'
import { useSite } from '../store'
import SyncView from './SyncView.vue'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('../api', async importOriginal => ({
  ...await importOriginal<typeof import('../api')>(),
  get: mocks.get,
  post: mocks.post,
}))

function message(id: string, overrides: Partial<Message> = {}): Message {
  return {
    id,
    channelId: '123',
    mediaId: 'm' + id,
    kind: 'video',
    date: '2026-01-01T00:00:00+00:00',
    caption: '模拟消息 ' + id,
    name: `clip-${id}.mp4`,
    bytes: 1024,
    status: 'missing',
    fileId: null,
    reason: null,
    candidates: [],
    ...overrides,
  }
}

const unmounts: Array<() => void> = []

beforeEach(() => {
  setActivePinia(createPinia())
  mocks.get.mockReset()
  mocks.post.mockReset().mockResolvedValue({})
})

afterEach(() => {
  for (const unmount of unmounts.splice(0)) unmount()
  vi.restoreAllMocks()
})

async function mountSync(path: string, messages: Message[], preview?: Record<string, unknown>) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/sync', component: SyncView }],
  })
  await router.push(path)
  await router.isReady()
  const pinia = createPinia()
  setActivePinia(pinia)
  const site = useSite()
  site.state = {
    volume: { online: true, reason: null },
    lastScan: null,
    mediaRevision: null,
    scanning: false,
    storageWarning: false,
    channel: { snapshotId: 'snap-1', title: '模拟频道', lastSync: '2026-01-01T00:00:00+00:00', counts: { missing: 1, review: 1 } },
    legacy: { owned: true, running: false, url: null, lastSeen: null, task: null },
    activeJob: {
      id: 'job-1', type: 'sync', status: 'running', snapshotId: null, error: null, retryAt: null,
      total: 0, completed: 0, failed: 0, review: 0, remaining: 0, scanned: 1234, current: null,
    },
    latestJob: null,
  }
  mocks.get.mockImplementation(async (req: string) => {
    if (req.startsWith('/channel/messages')) return { total: messages.length, page: 1, pageSize: 50, items: messages, snapshotId: 'snap-1' }
    if (req === '/channel/preview') return preview
    throw new Error('unexpected ' + req)
  })
  const wrapper = mount(SyncView, { attachTo: document.body, global: { plugins: [router, pinia] } })
  unmounts.push(() => wrapper.unmount())
  await flushPromises()
  return { wrapper, site, router }
}

describe('频道同步视图', () => {
  it('展示同步已扫描数量、筛选外勾选数、待核对原因和重复大小预览', async () => {
    const items = [
      message('1', { kind: 'video', status: 'missing' }),
      message('2', { kind: 'photo', status: 'review', bytes: 2048, reason: '文件大小未知或不匹配' }),
    ]
    const { wrapper, site, router } = await mountSync('/sync?kind=video', items, {
      snapshotId: 'snap-1', total: 2, review: 1, reviewKnownBytes: 2048, reviewUnknown: 1, knownBytes: 3072, unknown: 1,
    })
    expect(wrapper.text()).toContain('已扫描 1,234 条消息')
    expect(wrapper.text()).toContain('文件大小未知或不匹配')

    site.toggle(items[0], true)
    site.toggle(items[1], true)
    await flushPromises()
    expect(wrapper.get('.selection-bar').text()).toContain('其中 1 条不在当前筛选内')

    // 同步任务运行中应禁用“下载全部视频”，结束后可预览待核对重复大小。
    expect(wrapper.get('.channel-panel button').attributes('disabled')).toBeDefined()
    site.state!.activeJob = null
    await flushPromises()
    await wrapper.get('.channel-panel button').trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('可能重复 2.0 KiB，另有 1 条大小未知')

    // 刷新后已完成的消息应自动退出选择。
    items[0] = message('1', { kind: 'video', status: 'downloaded', fileId: 'a'.repeat(32) })
    await router.push('/sync?kind=all')
    await flushPromises()
    expect(site.selection['1']).toBeUndefined()
    expect(site.selection['2']).toBeDefined()
  })
})
