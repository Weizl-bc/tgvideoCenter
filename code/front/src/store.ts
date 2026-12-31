import { defineStore } from 'pinia'
import { ref } from 'vue'
import { get } from './api'
import type { Message, SiteState } from './types'

export const useSite = defineStore('site', () => {
  const state = ref<SiteState | null>(null)
  const connected = ref(false)
  const selection = ref<Record<string, Message>>({})
  const routes = ref<Record<string, string>>({})
  const positions = ref<Record<string, number>>({})
  const notice = ref('')
  let noticeTimer: ReturnType<typeof setTimeout> | undefined
  let events: EventSource | undefined
  let fallback: ReturnType<typeof setInterval> | undefined

  function notify(message: string) {
    notice.value = message
    clearTimeout(noticeTimer)
    noticeTimer = setTimeout(() => { notice.value = '' }, 4000)
  }
  async function refresh() {
    try { state.value = await get<SiteState>('/state'); connected.value = true }
    catch { connected.value = false }
  }
  function start() {
    void refresh()
    if (events) return
    events = new EventSource('/api/v1/events')
    events.addEventListener('state', event => {
      try { state.value = JSON.parse((event as MessageEvent).data) as SiteState; connected.value = true }
      catch { void refresh() }
    })
    events.onerror = () => { connected.value = false }
    fallback = setInterval(() => { if (!connected.value) void refresh() }, 3000)
  }
  function stop() { events?.close(); events = undefined; clearInterval(fallback) }
  function toggle(item: Message, checked: boolean) {
    if (checked) selection.value[item.id] = item
    else delete selection.value[item.id]
  }
  function clearSelection() { selection.value = {} }
  return { state, connected, selection, routes, positions, notice, notify, refresh, start, stop, toggle, clearSelection }
})
