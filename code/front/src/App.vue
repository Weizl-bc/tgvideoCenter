<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Activity, ArrowLeft, CircleAlert, Clapperboard, ExternalLink, HardDrive, Images,
  Menu, Play, Radio, Search, X,
} from 'lucide-vue-next'
import { useSite } from './store'
import { statusLabel } from './format'

const site = useSite()
const route = useRoute()
const router = useRouter()
const search = ref('')
const searchInput = ref<HTMLInputElement>()
const mobileMenuOpen = ref(false)
const mobileSearchOpen = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined
const nav = [
  { path: '/videos', label: '视频库', icon: Clapperboard },
  { path: '/photos', label: '图片库', icon: Images },
  { path: '/sync', label: '频道同步', icon: Radio },
]
const isWatch = computed(() => route.path.startsWith('/watch/'))
const watchBack = computed(() => {
  const from = typeof route.query.from === 'string' ? route.query.from : '/videos'
  return /^\/(videos|photos|sync)(?:\?|$)/.test(from) ? from : '/videos'
})
const section = computed(() => isWatch.value ? '播放详情' :
  nav.find(item => route.path === item.path)?.label || '视频库')
const job = computed(() => site.state?.activeJob || site.state?.latestJob)
const currentPercent = computed(() => {
  const current = job.value?.current
  return current?.totalBytes ? Math.min(100, current.receivedBytes / current.totalBytes * 100) : 0
})
watch(() => route.fullPath, () => {
  clearTimeout(timer)
  search.value = String(route.query.q || '')
  if (nav.some(item => item.path === route.path)) site.routes[route.path] = route.fullPath
}, { immediate: true })
watch(() => route.path, () => {
  mobileMenuOpen.value = false
  mobileSearchOpen.value = false
})
function searchChanged() {
  clearTimeout(timer)
  timer = setTimeout(() => {
    const path = isWatch.value ? '/videos' : route.path
    const query = { ...(isWatch.value ? {} : route.query), q: search.value.trim() || undefined, page: undefined }
    void router.replace({ path, query })
  }, 250)
}
async function toggleMobileSearch() {
  mobileMenuOpen.value = false
  mobileSearchOpen.value = !mobileSearchOpen.value
  if (mobileSearchOpen.value) {
    await nextTick()
    searchInput.value?.focus()
  }
}
function shortcut(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    mobileMenuOpen.value = false
    mobileSearchOpen.value = false
  }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    if (isWatch.value && window.matchMedia('(max-width: 760px)').matches) return
    event.preventDefault()
    mobileSearchOpen.value = true
    mobileMenuOpen.value = false
    void nextTick(() => searchInput.value?.focus())
  }
}
onMounted(() => { site.start(); window.addEventListener('keydown', shortcut) })
onUnmounted(() => { clearTimeout(timer); site.stop(); window.removeEventListener('keydown', shortcut) })
</script>

<template>
  <div class="app-shell" :class="{ 'is-watch': isWatch, 'mobile-search-open': mobileSearchOpen }">
    <header class="mobile-header">
      <RouterLink class="mobile-brand" :to="site.routes['/videos'] || '/videos'" aria-label="影库，返回视频库">
        <span class="brand-mark"><Play :size="18" fill="currentColor" /></span>
        <span>影库</span>
      </RouterLink>
      <RouterLink v-if="isWatch" class="mobile-back" :to="watchBack">
        <ArrowLeft :size="18" /> 返回列表
      </RouterLink>
      <template v-else>
        <div class="mobile-actions">
          <button type="button" class="mobile-icon" aria-label="搜索" :aria-expanded="mobileSearchOpen"
            @click="toggleMobileSearch">
            <X v-if="mobileSearchOpen" :size="20" /><Search v-else :size="20" />
          </button>
          <button type="button" class="mobile-icon" aria-label="导航" :aria-expanded="mobileMenuOpen"
            aria-controls="mobile-navigation" @click="mobileMenuOpen = !mobileMenuOpen; mobileSearchOpen = false">
            <X v-if="mobileMenuOpen" :size="20" /><Menu v-else :size="20" />
          </button>
        </div>
        <nav v-if="mobileMenuOpen" id="mobile-navigation" class="mobile-nav" aria-label="主导航">
          <RouterLink v-for="item in nav" :key="item.path" :to="site.routes[item.path] || item.path"
            :class="{ selected: route.path === item.path }" @click="mobileMenuOpen = false">
            <component :is="item.icon" :size="19" /> {{ item.label }}
          </RouterLink>
        </nav>
      </template>
    </header>
    <aside class="sidebar">
      <RouterLink class="brand" :to="site.routes['/videos'] || '/videos'">
        <span class="brand-mark"><Play :size="23" fill="currentColor" /></span>
        <span class="brand-name">影库 <small>LOCAL MEDIA</small></span>
      </RouterLink>
      <div class="side-label">媒体工作台</div>
      <nav class="main-nav" aria-label="主导航">
        <RouterLink v-for="item in nav" :key="item.path" :to="site.routes[item.path] || item.path"
          :class="{ selected: route.path === item.path || (item.path === '/videos' && route.path.startsWith('/watch')) }">
          <component :is="item.icon" :size="20" stroke-width="1.8" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </nav>
      <div class="sidebar-bottom">
        <div class="side-label">后台状态</div>
        <div class="side-status">
          <span class="status-icon"><Activity :size="17" /></span>
          <div>
            <strong>{{ site.state?.scanning ? '索引扫描中' : site.state?.legacy.running && !site.state.legacy.owned ? '旧看板运行中' :
              site.state?.activeJob ? statusLabel[site.state.activeJob.status] : '任务空闲' }}</strong>
            <small v-if="site.state?.legacy.running && !site.state.legacy.owned">只读观察进度</small>
            <small v-else>{{ site.state?.activeJob ? '后台任务持续运行' : '本机服务待命' }}</small>
          </div>
        </div>
        <div v-if="site.state?.activeJob?.current" class="side-progress">
          <div class="progress-track"><i :style="{ width: currentPercent + '%' }" /></div>
          <small>{{ Math.round(currentPercent) }}%</small>
        </div>
        <a v-if="site.state?.legacy.url" class="legacy-link" :href="site.state.legacy.url" target="_blank" rel="noopener noreferrer">
          打开旧看板 <ExternalLink :size="13" />
        </a>
        <RouterLink v-else-if="job && job.status !== 'finished'" class="legacy-link" to="/sync">查看任务</RouterLink>
      </div>
    </aside>
    <div class="workspace">
      <header class="topbar">
        <div class="breadcrumb"><span>工作台</span><b>/</b><strong>{{ section }}</strong></div>
        <div class="top-actions">
          <label class="search-box">
            <Search :size="18" />
            <input ref="searchInput" v-model="search" placeholder="搜索文件、说明或消息 ID" @input="searchChanged" />
            <kbd>⌘ K</kbd>
          </label>
          <span class="drive-pill" :class="{ offline: !site.state?.volume.online }">
            <HardDrive :size="16" /><i />{{ !site.connected ? '服务连接中' : site.state?.volume.online ? '外置盘在线' : '外置盘离线' }}
          </span>
        </div>
      </header>
      <div v-if="site.state?.storageWarning" class="global-warning"><CircleAlert :size="17" /> 本机索引暂未保存，连接恢复后将重试。</div>
      <main class="main-content"><RouterView /></main>
    </div>
    <Transition name="toast"><div v-if="site.notice" class="toast" role="status">{{ site.notice }}</div></Transition>
  </div>
</template>

<style scoped>
.mobile-header { display: none; }

@media (max-width: 760px) {
  .app-shell { display: block; }
  .mobile-header {
    position: relative;
    z-index: 5;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 52px;
    padding: max(6px, env(safe-area-inset-top)) 14px 6px;
    background: #14161e;
    border-bottom: 1px solid var(--line);
  }
  .mobile-brand, .mobile-actions, .mobile-back {
    display: inline-flex;
    align-items: center;
    gap: 8px;
  }
  .mobile-brand { font-size: 19px; font-weight: 750; letter-spacing: .04em; }
  .mobile-brand .brand-mark { width: 32px; height: 32px; border-radius: 10px; }
  .mobile-actions { gap: 2px; }
  .mobile-icon, .mobile-back {
    min-height: 40px;
    border: 0;
    background: transparent;
    color: #d9dce6;
  }
  .mobile-icon { display: grid; place-items: center; width: 40px; padding: 0; }
  .mobile-back { font-size: 14px; font-weight: 600; }
  .mobile-nav {
    position: absolute;
    top: calc(100% + 4px);
    right: 12px;
    display: grid;
    width: min(210px, calc(100vw - 24px));
    padding: 5px;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: #20232e;
    box-shadow: 0 8px 24px #0006;
  }
  .mobile-nav a {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 42px;
    padding: 0 12px;
    border-radius: 8px;
    color: #d6d9e3;
    font-size: 14px;
  }
  .mobile-nav a.selected { color: #ffad91; background: #302428; }
  .sidebar, .topbar { display: none; }
  .mobile-search-open:not(.is-watch) .topbar {
    display: flex;
    min-height: 0;
    padding: 8px 12px;
  }
  .mobile-search-open .top-actions { width: 100%; }
  .mobile-search-open .search-box { width: 100%; }
  .drive-pill { display: none; }
  .workspace .main-content { padding: 14px 12px 32px; }
  .is-watch .workspace .main-content { padding: 0; }
  .is-watch :deep(.watch-page) { padding: 0 12px 16px; }
  .is-watch :deep(.watch-top) { display: none; }
  .is-watch :deep(.player-host) { margin-inline: -12px; border-radius: 0; }
}
</style>
