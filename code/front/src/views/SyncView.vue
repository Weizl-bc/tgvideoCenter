<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Radio, RefreshCw, Download, Video, Image as ImageIcon, ShieldCheck, ExternalLink, LockKeyhole,
  CircleCheck, Clock3, AlertCircle, CircleHelp, ListFilter, Play, Pause, RotateCcw, FolderOpen, X, Check } from 'lucide-vue-next'
import { get, post, query, requestId } from '../api'
import { bytes, date, dateTime, statusLabel } from '../format'
import { useSite } from '../store'
import type { Job, Message, Page } from '../types'
import Pagination from '../components/Pagination.vue'
import SelectBox from '../components/SelectBox.vue'
import ModalFrame from '../components/ModalFrame.vue'
import PhotoViewer from '../components/PhotoViewer.vue'

interface Preview {
  snapshotId: string | null
  total: number
  review: number
  reviewKnownBytes?: number
  reviewUnknown?: number
  knownBytes: number
  unknown: number
}
const site = useSite()
const route = useRoute()
const router = useRouter()
const data = ref<Page<Message> & { snapshotId: string | null }>({ total: 0, page: 1, pageSize: 50, items: [], snapshotId: null })
const error = ref('')
const loading = ref(false)
const modal = ref<'takeover' | 'selected' | 'all' | 'review' | 'job' | ''>('')
const preview = ref<Preview | null>(null)
const approved = ref(false)
const reviewItem = ref<Message | null>(null)
const jobDetail = ref<Job | null>(null)
const photoId = ref('')
const busy = ref(false)
const kind = computed(() => ['video', 'photo'].includes(String(route.query.kind)) ? String(route.query.kind) : 'all')
const status = computed(() => ['downloaded', 'missing', 'downloading', 'queued', 'failed', 'review'].includes(String(route.query.status))
  ? String(route.query.status) : 'all')
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const size = computed(() => [50, 100, 200].includes(Number(route.query.size)) ? Number(route.query.size) : 50)
const counts = computed(() => site.state?.channel.counts || {})
const total = computed(() => Object.values(counts.value).reduce((a, b) => a + b, 0))
const selected = computed(() => Object.values(site.selection))
const outsideCount = computed(() => {
  const term = String(route.query.q || '').trim().toLowerCase()
  return selected.value.filter(m =>
    (kind.value !== 'all' && m.kind !== kind.value) ||
    (status.value !== 'all' && m.status !== status.value) ||
    (term && ![m.id, m.name || '', m.caption || ''].join(' ').toLowerCase().includes(term))
  ).length
})
const selectable = (m: Message) => ['missing', 'failed', 'review'].includes(m.status)
const pageSelectable = computed(() => data.value.items.filter(selectable))
const pageChecked = computed(() => !!pageSelectable.value.length && pageSelectable.value.every(m => !!site.selection[m.id]))
const pageMixed = computed(() => !pageChecked.value && pageSelectable.value.some(m => !!site.selection[m.id]))
const canWrite = computed(() => !!site.state?.legacy.owned && !!site.state?.volume.online && !site.state?.activeJob)
const job = computed(() => site.state?.activeJob || (site.state?.latestJob?.type !== 'scan' ? site.state?.latestJob : null))
const percent = computed(() => job.value?.current?.totalBytes
  ? Math.min(100, job.value.current.receivedBytes / job.value.current.totalBytes * 100) : 0)
const tabs = [
  { key: 'all', label: '全部媒体', icon: Radio },
  { key: 'downloaded', label: '已下载', icon: CircleCheck },
  { key: 'missing', label: '未下载', icon: Clock3 },
  { key: 'downloading', label: '下载中', icon: Download },
  { key: 'failed', label: '下载失败', icon: AlertCircle },
  { key: 'review', label: '待核对', icon: CircleHelp },
]
let controller: AbortController | undefined
let previousSnapshot: string | null | undefined
watch([() => route.fullPath, () => site.state?.channel.snapshotId,
  () => site.state?.latestJob?.id, () => site.state?.latestJob?.status], async () => {
  const snapshot = site.state?.channel.snapshotId
  if (previousSnapshot !== undefined && snapshot !== previousSnapshot) {
    site.clearSelection()
  }
  previousSnapshot = snapshot
  controller?.abort()
  controller = new AbortController()
  const current = controller
  loading.value = true
  error.value = ''
  try {
    const refreshed = await get<Page<Message> & { snapshotId: string | null }>('/channel/messages?' + query({
      kind: kind.value, status: status.value, q: String(route.query.q || ''),
      page: page.value, pageSize: size.value, snapshotId: snapshot,
    }), current.signal)
    if (current.signal.aborted) return
    data.value = refreshed
    for (const item of refreshed.items) {
      if (site.selection[item.id]) {
        if (selectable(item)) site.selection[item.id] = item
        else site.toggle(item, false)
      }
    }
  } catch (e) { if (!current.signal.aborted) error.value = (e as Error).message }
  finally { if (!current.signal.aborted) loading.value = false }
}, { immediate: true })
function update(values: Record<string, string | number | undefined>) {
  void router.push({ query: { ...route.query, ...values } })
}
function togglePage(checked: boolean) { pageSelectable.value.forEach(m => site.toggle(m, checked)) }
function selectedPreview() {
  const list = selected.value
  const reviewList = list.filter(m => m.status === 'review')
  preview.value = { snapshotId: data.value.snapshotId, total: list.length,
    review: reviewList.length,
    reviewKnownBytes: reviewList.reduce((sum, m) => sum + (m.bytes || 0), 0),
    reviewUnknown: reviewList.filter(m => !m.bytes).length,
    knownBytes: list.reduce((sum, m) => sum + (m.bytes || 0), 0), unknown: list.filter(m => !m.bytes).length }
  approved.value = false
  modal.value = 'selected'
}
async function allPreview() {
  try { preview.value = await get<Preview>('/channel/preview'); approved.value = false; modal.value = 'all' }
  catch (e) { site.notify((e as Error).message) }
}
async function run(path: string, body: unknown = {}) {
  busy.value = true
  try {
    await post(path, body)
    modal.value = ''
    await site.refresh()
    return true
  } catch (e) { site.notify((e as Error).message); return false }
  finally { busy.value = false }
}
async function submitDownload() {
  const scope = modal.value === 'all' ? 'allVideos' : 'selected'
  const ok = await run('/jobs/download', { requestId: requestId(), scope, snapshotId: preview.value?.snapshotId,
    messageIds: scope === 'selected' ? selected.value.map(m => m.id) : [], includeUnverified: approved.value })
  if (ok && scope === 'selected') site.clearSelection()
}
function sync() { void run('/jobs/sync', { requestId: requestId() }) }
async function importLegacy() {
  try {
    const result = await post<{ imported: boolean; count?: number; reason?: string }>('/control/import-legacy')
    site.notify(result.imported ? '已导入 ' + result.count + ' 条旧消息' : result.reason || '没有可导入的记录')
    await site.refresh()
  } catch (e) { site.notify((e as Error).message) }
}
function action(id: string, value: 'pause' | 'resume' | 'retry') {
  void run('/jobs/' + id + '/' + value, { requestId: requestId() })
}
async function inspectJob() {
  if (!job.value) return
  try { jobDetail.value = await get<Job>('/jobs/' + job.value.id); modal.value = 'job' }
  catch (e) { site.notify((e as Error).message) }
}
function inspectReview(item: Message) { reviewItem.value = item; modal.value = 'review' }
async function confirmMatch(fileId: string) {
  if (!reviewItem.value) return
  const item = reviewItem.value
  if (await run('/channel/match', { channelId: item.channelId, messageId: item.id, mediaId: item.mediaId, fileId })) {
    site.toggle(item, false)
    const refreshed = await get<Page<Message>>('/channel/messages?' + query({ kind: kind.value, status: status.value,
      q: String(route.query.q || ''), page: page.value, pageSize: size.value }))
    data.value = { ...data.value, ...refreshed }
  }
}
async function reveal(id: string) {
  try { await post('/media/' + id + '/reveal'); site.notify('已在访达定位') }
  catch (e) { site.notify((e as Error).message) }
}
function openMedia(item: Message) {
  if (!item.fileId) return
  if (item.kind === 'photo') photoId.value = item.fileId
  else void router.push({ path: '/watch/' + item.fileId, query: { from: route.fullPath } })
}
</script>

<template>
  <div class="page sync-page">
    <div class="page-heading">
      <div><div class="eyebrow"><Radio :size="15" /> Telegram 工作台</div><h1>频道同步</h1>
        <p>核对频道媒体，管理同步与下载队列。</p></div>
      <div class="button-row">
        <button v-if="site.state?.legacy.owned && site.state?.channel.title === '当前 Telegram 频道'" class="secondary"
          :disabled="!!site.state?.activeJob" @click="importLegacy">导入旧记录</button>
        <button v-if="site.state?.legacy.owned" class="secondary" :disabled="(!!site.state?.activeJob && site.state.activeJob.status !== 'paused') || busy" @click="run('/control/release')"><LockKeyhole :size="16" /> 释放接管</button>
        <button class="primary" :disabled="!canWrite || busy" @click="sync"><RefreshCw :size="16" /> 同步频道</button>
      </div>
    </div>
    <div v-if="!site.state?.legacy.owned" class="handoff-banner">
      <span class="banner-icon"><ShieldCheck :size="22" /></span>
      <div><strong>{{ site.state?.legacy.running ? '旧看板正在运行，当前为只读模式' : '频道尚未接管' }}</strong>
        <p>{{ site.state?.legacy.running ? '本地媒体可继续浏览，频道写入由旧看板独占。' : '旧程序退出并释放互斥锁后，可以显式接管频道。' }}</p>
        <small v-if="site.state?.legacy.task?.active">旧任务进行中
          <template v-if="site.state.legacy.task.percent != null"> · {{ site.state.legacy.task.percent }}%</template>
          <template v-if="site.state.legacy.task.speed != null"> · 本文件平均 {{ site.state.legacy.task.speed.toFixed(2) }} MiB/s</template>
        </small>
      </div>
      <a v-if="site.state?.legacy.url" class="secondary" :href="site.state.legacy.url" target="_blank" rel="noopener noreferrer">旧看板 <ExternalLink :size="15" /></a>
      <button v-else class="secondary" :disabled="busy" @click="modal = 'takeover'"><LockKeyhole :size="16" /> 接管频道</button>
    </div>
    <div class="channel-panel">
      <div class="channel-icon"><Radio :size="23" /></div>
      <div><span class="overline">当前频道</span><h2>{{ site.state?.channel.title || '当前 Telegram 频道' }}</h2>
        <p>最近成功同步：{{ dateTime(site.state?.channel.lastSync) }}</p></div>
      <button class="secondary" :disabled="!canWrite || busy" @click="allPreview"><Video :size="16" /> 下载全部视频</button>
    </div>
    <section v-if="job" class="task-panel">
      <div class="panel-title"><div><div class="eyebrow"><ListFilter :size="14" /> 后台任务</div>
        <h2>{{ job.type === 'sync' ? '频道同步' : job.type === 'allVideos' ? '批量视频下载' : '选择下载' }}
          <span class="status-badge" :class="job.status">{{ statusLabel[job.status] }}</span></h2></div>
        <div class="button-row">
          <button class="secondary" @click="inspectJob">任务详情</button>
          <button v-if="['queued','running','waiting'].includes(job.status)" class="secondary" @click="action(job.id, 'pause')"><Pause :size="15" /> 暂停</button>
          <button v-if="job.status === 'paused'" class="secondary" :disabled="!site.state?.legacy.owned" @click="action(job.id, 'resume')"><Play :size="15" /> 恢复</button>
          <button v-if="job.status === 'finished' && job.failed" class="secondary" :disabled="!site.state?.legacy.owned" @click="action(job.id, 'retry')"><RotateCcw :size="15" /> 重试失败</button>
        </div>
      </div>
      <div v-if="job.type !== 'sync' && job.total > 0" class="task-progress">
        <div class="progress-track"><i :style="{ width: (job.total ? job.completed / job.total * 100 : 0) + '%' }" /></div>
        <span>完成 {{ job.completed }} / {{ job.total }} · 失败 {{ job.failed }} · 剩余 {{ job.remaining }}</span>
      </div>
      <p v-else-if="job.scanned != null && job.status === 'running'" class="muted">已扫描 {{ job.scanned.toLocaleString() }} 条消息</p>
      <p v-if="job.current" class="muted">消息 {{ job.current.messageId }} · {{ bytes(job.current.receivedBytes) }}
        <template v-if="job.current.totalBytes"> / {{ bytes(job.current.totalBytes) }} · {{ Math.round(percent) }}%</template>
        <template v-if="job.current.bytesPerSecond"> · {{ (job.current.bytesPerSecond / 1048576).toFixed(2) }} MiB/s</template>
      </p>
      <p v-if="job.error" class="warning-text">{{ job.error }}</p>
      <p v-if="job.retryAt" class="muted">下次重试：{{ dateTime(job.retryAt) }}</p>
    </section>
    <div class="stat-grid">
      <button v-for="tab in tabs" :key="tab.key" class="stat-card" :class="{ chosen: status === tab.key }"
        @click="update({ status: tab.key === 'all' ? undefined : tab.key, page: undefined })">
        <component :is="tab.icon" :size="18" /><span>{{ tab.label }}</span><strong>{{ (tab.key === 'all' ? total : counts[tab.key] || 0).toLocaleString() }}</strong>
      </button>
    </div>
    <section class="message-panel">
      <div class="panel-title">
        <div><div class="eyebrow">消息清单</div><h2>频道媒体 <small>按消息计数</small></h2></div>
        <div class="sort-control"><ListFilter :size="16" /><select :value="kind" aria-label="媒体类型"
          @change="update({ kind: ($event.target as HTMLSelectElement).value, page: undefined })">
          <option value="all">全部类型</option><option value="video">视频</option><option value="photo">图片</option>
        </select></div>
      </div>
      <div v-if="selected.length" class="selection-bar"><span>已选择 <b>{{ selected.length }}</b> 条消息，跨页保留<template v-if="outsideCount">（其中 {{ outsideCount }} 条不在当前筛选内）</template></span>
        <div class="button-row"><button class="text-button" @click="site.clearSelection()"><X :size="15" /> 清空</button>
          <button class="primary" :disabled="!canWrite || busy" @click="selectedPreview"><Download :size="15" /> 下载已选</button></div>
      </div>
      <div v-if="error" class="empty-state"><AlertCircle :size="26" /><p>{{ error }}</p></div>
      <div v-else-if="!loading && !data.items.length" class="empty-state">
        <span class="empty-icon"><Radio :size="28" /></span><h3>暂无频道媒体</h3>
        <p>{{ site.state?.channel.snapshotId ? '尝试调整筛选条件。' : '接管频道并同步后，消息会显示在这里。' }}</p>
      </div>
      <div v-else class="table-wrap">
        <table class="message-table">
          <thead><tr><th><SelectBox :checked="pageChecked" :mixed="pageMixed" :disabled="!pageSelectable.length || !canWrite"
            label="选择本页可下载消息" @change="togglePage" /></th><th>消息</th><th>类型</th><th>时间</th><th>大小</th><th>状态</th><th>操作</th></tr></thead>
          <tbody><tr v-for="item in data.items" :key="item.id">
            <td><SelectBox :checked="!!site.selection[item.id]" :disabled="!selectable(item) || !canWrite"
              :label="'选择消息 ' + item.id" @change="checked => site.toggle(item, checked)" /></td>
            <td class="message-name"><strong>{{ item.caption.split('\n')[0] || item.name || '消息 ' + item.id }}</strong><small>#{{ item.id }}<template v-if="item.reason && (item.status === 'review' || item.status === 'failed')"> · {{ item.reason }}</template></small></td>
            <td><span class="type-tag"><Video v-if="item.kind === 'video'" :size="14" /><ImageIcon v-else :size="14" /> {{ item.kind === 'video' ? '视频' : '图片' }}</span></td>
            <td>{{ date(item.date) }}</td><td>{{ bytes(item.bytes) }}</td>
            <td><span class="status-badge" :class="item.status">{{ statusLabel[item.status] }}</span></td>
            <td><button v-if="item.fileId" class="text-button" @click="openMedia(item)">查看</button>
              <button v-else-if="item.status === 'review'" class="text-button" @click="inspectReview(item)">核对</button><span v-else class="muted">—</span></td>
          </tr></tbody>
        </table>
      </div>
      <Pagination :page="page" :size="size" :total="data.total" :sizes="[50,100,200]"
        @page="n => update({ page: n === 1 ? undefined : n })" @size="n => update({ size: n, page: undefined })" />
    </section>
    <ModalFrame v-if="modal === 'takeover'" title="接管频道" @close="modal = ''">
      <p class="modal-copy">请确认旧看板已退出。系统会先检查旧程序的互斥锁，取得独占权后才允许频道同步和下载。</p>
      <div class="modal-actions"><button class="secondary" @click="modal = ''">取消</button>
        <button class="primary" :disabled="busy" @click="run('/control/takeover')"><LockKeyhole :size="16" /> 确认接管</button></div>
    </ModalFrame>
    <ModalFrame v-if="modal === 'selected' || modal === 'all'" :title="modal === 'all' ? '确认下载全部视频' : '确认下载已选'" @close="modal = ''">
      <p class="modal-copy">{{ modal === 'all' ? '先同步频道，再按时间和消息编号从新到旧下载视频。' : '仅处理已选择的消息。' }}</p>
      <div class="preview-summary"><strong>{{ preview?.total || 0 }} 条</strong><span>已知大小 {{ bytes(preview?.knownBytes) }} · 大小未知 {{ preview?.unknown || 0 }} 条</span></div>
      <p v-if="modal === 'all'" class="muted">同步后新增的待核对消息将保留，需单独确认。</p>
      <div v-if="preview?.review" class="approval-check">
        <SelectBox :checked="approved" label="确认待核对项另存一份" @change="v => approved = v" />
        <span @click="approved = !approved">待核对 {{ preview.review }} 条<template v-if="preview.reviewKnownBytes || preview.reviewUnknown">（可能重复 {{ bytes(preview.reviewKnownBytes) }}<template v-if="preview.reviewUnknown">，另有 {{ preview.reviewUnknown }} 条大小未知</template>）</template>，允许另存一份</span>
      </div>
      <div class="modal-actions"><button class="secondary" @click="modal = ''">取消</button>
        <button class="primary" :disabled="busy || !preview?.total || (modal === 'selected' && !!preview.review && !approved)" @click="submitDownload">开始下载</button></div>
    </ModalFrame>
    <ModalFrame v-if="modal === 'review' && reviewItem" title="核对已有文件" @close="modal = ''">
      <p class="modal-copy">消息 #{{ reviewItem.id }} · {{ reviewItem.reason || '文件对应关系需要确认' }}</p>
      <div v-for="candidate in reviewItem.candidates" :key="candidate.id" class="candidate">
        <div><strong>{{ candidate.title }}</strong><small>{{ bytes(candidate.bytes) }}</small></div>
        <div class="button-row"><button class="icon-button" aria-label="访达定位" @click="reveal(candidate.id)"><FolderOpen :size="16" /></button>
          <button class="secondary" :disabled="!canWrite || busy" @click="confirmMatch(candidate.id)"><Check :size="15" /> 确认为已有</button></div>
      </div>
      <p v-if="!reviewItem.candidates.length" class="muted">暂无可确认的候选文件，请刷新索引。</p>
    </ModalFrame>
    <ModalFrame v-if="modal === 'job' && jobDetail" title="任务详情" wide @close="modal = ''">
      <p class="modal-copy">完成 {{ jobDetail.completed }} / {{ jobDetail.total }} · 失败 {{ jobDetail.failed }} · 待核对 {{ jobDetail.review }}</p>
      <div class="job-list"><div v-for="item in jobDetail.items?.filter(i => i.status === 'failed' || i.status === 'review')" :key="item.id" class="candidate">
        <strong>#{{ item.id }}</strong><span class="status-badge" :class="item.status">{{ statusLabel[item.status] }}</span><small>{{ item.error }}</small>
      </div></div>
      <p v-if="!jobDetail.failed && !jobDetail.review" class="muted">没有失败或待核对的任务项。</p>
    </ModalFrame>
    <PhotoViewer v-if="photoId" :initial-id="photoId" :list-query="{}" @close="photoId = ''" />
  </div>
</template>
