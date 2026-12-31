<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Clapperboard, Images, Play, RefreshCw, SlidersHorizontal, History, FolderSearch } from 'lucide-vue-next'
import { get, post, query, requestId } from '../api'
import { bytes, date, duration } from '../format'
import { useSite } from '../store'
import type { Media, MediaKind, Page, Job } from '../types'
import MediaCard from '../components/MediaCard.vue'
import CoverImage from '../components/CoverImage.vue'
import Pagination from '../components/Pagination.vue'
import PhotoViewer from '../components/PhotoViewer.vue'

const props = defineProps<{ kind: MediaKind }>()
const route = useRoute()
const router = useRouter()
const site = useSite()
const data = ref<Page<Media>>({ total: 0, page: 1, pageSize: 24, items: [] })
const loading = ref(false)
const error = ref('')
const photoId = ref('')
const page = computed(() => Math.max(1, Number(route.query.page) || 1))
const size = computed(() => [24, 48, 96].includes(Number(route.query.size)) ? Number(route.query.size) : 24)
const sort = computed(() => route.query.sort === 'size' ? 'size' : 'newest')
const continuing = computed(() => route.query.continue === 'true' && props.kind === 'video')
const listQuery = computed(() => ({ q: String(route.query.q || ''), sort: sort.value, continueWatching: continuing.value }))
const featured = computed(() => props.kind === 'video' && page.value === 1 && !listQuery.value.q && !continuing.value &&
  sort.value === 'newest' && data.value.items[0]?.kind === 'video' ? data.value.items[0] : null)
const visibleItems = computed(() => featured.value ? data.value.items.slice(1) : data.value.items)
let controller: AbortController | undefined
watch([() => route.fullPath, () => site.state?.lastScan, () => site.state?.mediaRevision, () => site.state?.latestJob?.status === 'finished' ? site.state?.latestJob?.id : ''],
  async () => {
    controller?.abort()
    controller = new AbortController()
    const current = controller
    loading.value = true
    error.value = ''
    try {
      data.value = await get<Page<Media>>('/library?' + query({
        kind: props.kind, ...listQuery.value, page: page.value, pageSize: size.value,
      }), current.signal)
    } catch (e) { if (!current.signal.aborted) error.value = (e as Error).message }
    finally { if (!current.signal.aborted) loading.value = false }
  }, { immediate: true })
function update(values: Record<string, string | number | undefined>) {
  void router.push({ query: { ...route.query, ...values } })
}
function changePage(next: number) {
  update({ page: next === 1 ? undefined : next })
  window.scrollTo({ top: 0, behavior: 'smooth' })
}
function open(item: Media) {
  if (item.kind === 'photo') { photoId.value = item.id; return }
  site.positions[route.fullPath] = window.scrollY
  void router.push({ path: '/watch/' + encodeURIComponent(item.id), query: { from: route.fullPath, play: '1' } })
}
async function scan() {
  try {
    await post<Job>('/jobs/scan', { requestId: requestId() })
    site.notify('索引刷新已开始')
    void site.refresh()
  } catch (e) { site.notify((e as Error).message) }
}
onMounted(async () => {
  await nextTick()
  const position = site.positions[route.fullPath]
  if (position) requestAnimationFrame(() => window.scrollTo(0, position))
})
</script>

<template>
  <div class="page library-page">
    <div class="page-heading">
      <h1>{{ kind === 'video' ? '视频库' : '图片库' }}</h1>
      <button class="secondary" :disabled="!site.state?.volume.online" @click="scan"><RefreshCw :size="16" /> 刷新索引</button>
    </div>
    <section v-if="featured" class="featured-section" aria-label="最近添加的视频">
      <button type="button" class="featured-video" :aria-label="'播放 ' + featured.title" @click="open(featured)">
        <span class="featured-art">
          <CoverImage :src="featured.cover" kind="video" />
          <span class="featured-cover-play" aria-hidden="true"><Play :size="22" fill="currentColor" /></span>
        </span>
        <span class="featured-copy">
          <span class="featured-title">{{ featured.title }}</span>
          <span class="featured-meta">
            <span>{{ date(featured.date) }}</span><i />
            <span>{{ duration(featured.durationMs) }}</span><i />
            <span>{{ bytes(featured.bytes) }}</span>
          </span>
          <span class="featured-play"><Play :size="16" fill="currentColor" /> 播放视频</span>
        </span>
      </button>
    </section>
    <section>
      <div class="library-heading">
        <div class="tabs">
          <button :class="{ active: !continuing }" @click="update({ continue: undefined, page: undefined })">
            <component :is="kind === 'video' ? Clapperboard : Images" :size="16" /> {{ kind === 'video' ? '全部视频' : '全部图片' }}
          </button>
          <button v-if="kind === 'video'" :class="{ active: continuing }" @click="update({ continue: 'true', page: undefined })">
            <History :size="16" /> 继续观看
          </button>
        </div>
        <div class="sort-control"><SlidersHorizontal :size="15" />
          <select :value="sort" aria-label="排序" @change="update({ sort: ($event.target as HTMLSelectElement).value, page: undefined })">
            <option value="newest">最新优先</option><option value="size">大小优先</option>
          </select>
        </div>
      </div>
      <div class="result-caption"><span>{{ listQuery.q ? '搜索结果' : continuing ? '继续观看' : '媒体列表' }}</span><b>{{ data.total.toLocaleString() }} {{ kind === 'video' ? '个视频' : '张图片' }}<template v-if="data.fileCount && data.fileCount !== data.total">（共 {{ data.fileCount.toLocaleString() }} 个文件）</template></b></div>
      <div v-if="error" class="empty-state"><FolderSearch :size="30" /><h3>暂时无法加载</h3><p>{{ error }}</p></div>
      <div v-else-if="!loading && !data.items.length" class="empty-state">
        <span class="empty-icon"><FolderSearch :size="30" /></span>
        <h3>{{ listQuery.q ? '没有找到匹配的媒体' : continuing ? '还没有继续观看记录' : '媒体库还没有内容' }}</h3>
        <p>{{ listQuery.q ? '尝试调整搜索词或切换筛选条件。' : site.state?.volume.online ? '刷新索引以发现外置盘中的媒体。' : '连接外置盘后刷新索引。' }}</p>
        <button v-if="!listQuery.q && !continuing && site.state?.volume.online" class="secondary" @click="scan"><RefreshCw :size="16" /> 刷新索引</button>
      </div>
      <div v-else class="media-grid" :class="{ 'photos-grid': kind === 'photo' }">
        <MediaCard v-for="item in visibleItems" :key="item.id" :media="item" @open="open" />
        <template v-if="loading && !data.items.length"><div v-for="n in 8" :key="n" class="skeleton-card" /></template>
      </div>
      <Pagination v-if="data.total" :page="page" :size="size" :total="data.total" :sizes="[24,48,96]"
        @page="changePage" @size="n => update({ size: n, page: undefined })" />
    </section>
    <PhotoViewer v-if="photoId" :initial-id="photoId" :list-query="listQuery" @close="photoId = ''" />
  </div>
</template>

<style scoped>
.library-page { min-width: 0; }
.page-heading { margin-bottom: 22px; }
.featured-section { margin-bottom: 30px; }
.featured-video {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(0, 1fr);
  width: 100%;
  min-width: 0;
  padding: 0;
  overflow: hidden;
  text-align: left;
  border: 1px solid #34333e;
  border-radius: 18px;
  background: linear-gradient(125deg, #2b242d, #1b1d27 75%);
  color: inherit;
}
.featured-video:hover { border-color: #8b5a50; }
.featured-art {
  position: relative;
  display: block;
  min-width: 0;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  background: #252937;
}
.featured-cover-play {
  position: absolute;
  right: 12px;
  bottom: 12px;
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border: 1px solid #ffffff80;
  border-radius: 50%;
  color: #fff;
  background: #11131bb8;
  opacity: 0;
  transition: opacity .15s;
}
.featured-video:hover .featured-cover-play, .featured-video:focus-visible .featured-cover-play { opacity: 1; }
.featured-copy {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  min-width: 0;
  padding: clamp(18px, 2.6vw, 42px);
}
.featured-title {
  display: -webkit-box;
  overflow: hidden;
  color: #f3f2f6;
  font-size: clamp(20px, 2.1vw, 34px);
  font-weight: 700;
  line-height: 1.25;
  overflow-wrap: anywhere;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
}
.featured-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin-top: 12px; color: var(--muted); font-size: 13px; }
.featured-meta i { width: 3px; height: 3px; border-radius: 50%; background: var(--muted); }
.featured-play {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin-top: 20px;
  padding: 9px 14px;
  border-radius: 9px;
  background: var(--button);
  color: #fff;
  font-size: 14px;
  font-weight: 650;
}
.library-page :deep(.media-grid:not(.photos-grid)) {
  grid-template-columns: repeat(auto-fill, minmax(min(260px, 100%), 1fr));
  gap: 24px 16px;
}
@media (max-width: 760px) {
  .page-heading { align-items: center; margin-bottom: 12px; }
  .page-heading h1 { font-size: 24px; }
  .page-heading .secondary { min-height: 34px; padding: 0 9px; font-size: 12px; }
  .featured-section { margin-bottom: 18px; }
  .featured-video { grid-template-columns: minmax(0, 1fr); border-radius: 12px; background: transparent; border: 0; }
  .featured-art { border-radius: 12px; }
  .featured-cover-play { opacity: 1; width: 34px; height: 34px; right: 8px; bottom: 8px; }
  .featured-copy { padding: 9px 2px 0; }
  .featured-title { font-size: 17px; -webkit-line-clamp: 2; }
  .featured-meta, .featured-play { display: none; }
  .library-heading { gap: 4px; flex-wrap: wrap; }
  .tabs { gap: 12px; }
  .tabs button { font-size: 13px; gap: 5px; }
  .result-caption { margin: 14px 0 10px; }
  .library-page :deep(.media-grid), .library-page :deep(.media-grid:not(.photos-grid)) {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px 10px;
  }
  .library-page :deep(.card-info) { padding-top: 7px; }
  .library-page :deep(.card-info strong) { font-size: 14px; }
  .library-page :deep(.card-meta) { display: none; }
}
</style>
