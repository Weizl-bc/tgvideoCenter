<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-vue-next'

type PageToken =
  | { key: string; type: 'page'; value: number }
  | { key: string; type: 'gap'; target: number; label: string }

const props = defineProps<{ page: number; size: number; total: number; sizes: number[] }>()
const emit = defineEmits<{ page: [number]; size: [number] }>()
const jump = ref('')

const pages = computed(() => Math.max(1, Math.ceil(props.total / props.size)))
const current = computed(() => Math.min(Math.max(1, props.page), pages.value))
const tokens = computed<PageToken[]>(() => {
  const totalPages = pages.value
  const active = current.value
  const items: PageToken[] = []
  if (totalPages <= 7) {
    for (let i = 1; i <= totalPages; i++) items.push({ key: 'p-' + i, type: 'page', value: i })
    return items
  }
  const start = Math.max(2, Math.min(active - 1, totalPages - 4))
  const end = Math.min(totalPages - 1, Math.max(active + 1, 5))
  items.push({ key: 'p-1', type: 'page', value: 1 })
  if (start > 2) items.push({ key: 'gap-left', type: 'gap', target: Math.max(1, active - 5), label: '向前跳 5 页' })
  for (let i = start; i <= end; i++) items.push({ key: 'p-' + i, type: 'page', value: i })
  if (end < totalPages - 1) items.push({ key: 'gap-right', type: 'gap', target: Math.min(totalPages, active + 5), label: '向后跳 5 页' })
  items.push({ key: 'p-' + totalPages, type: 'page', value: totalPages })
  return items
})

function go(target: number) {
  const next = Math.min(Math.max(1, target), pages.value)
  if (next !== props.page) emit('page', next)
}

function submitJump() {
  const parsed = Number.parseInt(jump.value.trim(), 10)
  jump.value = ''
  if (!Number.isFinite(parsed) || parsed < 1) return
  go(parsed)
}
</script>

<template>
  <div class="pagination">
    <span class="pagination-summary">共 {{ total.toLocaleString() }} 条 · 第 {{ current }} / {{ pages }} 页</span>
    <div class="page-controls">
      <button type="button" class="icon-button" :disabled="current <= 1" aria-label="第一页" title="第一页" @click="go(1)">
        <ChevronsLeft :size="17" />
      </button>
      <button type="button" class="icon-button" :disabled="current <= 1" aria-label="上一页" title="上一页" @click="go(current - 1)">
        <ChevronLeft :size="18" />
      </button>
      <div class="page-list" role="navigation" aria-label="页码">
        <template v-for="token in tokens" :key="token.key">
          <button
            v-if="token.type === 'page'"
            type="button"
            class="page-chip"
            :class="{ active: token.value === current }"
            :aria-current="token.value === current ? 'page' : undefined"
            :aria-label="'第 ' + token.value + ' 页'"
            @click="go(token.value)"
          >{{ token.value }}</button>
          <button
            v-else
            type="button"
            class="page-gap"
            :aria-label="token.label"
            :title="token.label"
            @click="go(token.target)"
          >…</button>
        </template>
      </div>
      <button type="button" class="icon-button" :disabled="current >= pages" aria-label="下一页" title="下一页" @click="go(current + 1)">
        <ChevronRight :size="18" />
      </button>
      <button type="button" class="icon-button" :disabled="current >= pages" aria-label="最后一页" title="最后一页" @click="go(pages)">
        <ChevronsRight :size="17" />
      </button>
      <form v-if="pages > 1" class="page-jump" @submit.prevent="submitJump">
        <label>
          <span>跳至</span>
          <input
            v-model="jump"
            type="text"
            inputmode="numeric"
            pattern="[0-9]*"
            :placeholder="String(current)"
            aria-label="跳转页码"
          />
          <span>页</span>
        </label>
        <button type="submit" class="secondary jump-button">跳转</button>
      </form>
      <select :value="size" aria-label="每页条数" @change="emit('size', Number(($event.target as HTMLSelectElement).value))">
        <option v-for="n in sizes" :key="n" :value="n">{{ n }} / 页</option>
      </select>
    </div>
  </div>
</template>

<style scoped>
.pagination { flex-wrap: wrap; gap: 12px 16px; }
.pagination-summary { font-variant-numeric: tabular-nums; white-space: nowrap; }
.page-controls { flex-wrap: wrap; gap: 6px; }
.page-list { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.page-chip, .page-gap {
  min-width: 34px;
  height: 35px;
  padding: 0 8px;
  border-radius: 8px;
  border: 1px solid #383c49;
  background: #20232d;
  color: #e1e4ec;
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.page-chip:hover:not(.active), .page-gap:hover { background: #292d39; border-color: #555b6b; }
.page-chip.active {
  background: var(--button);
  border-color: #df6744;
  color: #fff;
}
.page-gap {
  min-width: 28px;
  padding: 0 4px;
  border-color: transparent;
  background: transparent;
  color: var(--muted);
}
.page-jump {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: 4px;
  font-size: 13px;
  color: var(--muted);
}
.page-jump label { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.page-jump input {
  width: 54px;
  height: 35px;
  padding: 0 6px;
  border: 1px solid #383c49;
  border-radius: 8px;
  background: #1c1f29;
  color: #f2f3f7;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.jump-button { min-height: 35px; padding: 0 10px; font-size: 13px; }
@media (max-width: 760px) {
  .page-controls { width: 100%; }
  .page-chip, .page-gap, .icon-button { min-width: 34px; height: 36px; }
  .page-jump { margin-left: 0; }
  .page-jump input { width: 60px; height: 36px; font-size: 16px; }
  .jump-button { min-height: 36px; }
}
</style>
