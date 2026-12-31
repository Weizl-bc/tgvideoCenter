<script setup lang="ts">
import { Play, CalendarDays, Film } from 'lucide-vue-next'
import type { Media } from '../types'
import { bytes, date, duration } from '../format'
import CoverImage from './CoverImage.vue'
defineProps<{ media: Media }>()
const emit = defineEmits<{ open: [Media] }>()
</script>
<template>
  <button class="media-card" :class="{ 'photo-card': media.kind === 'photo' }" @click="emit('open', media)">
    <div class="card-visual">
      <CoverImage :src="media.cover" :kind="media.kind" />
      <template v-if="media.kind === 'video'">
        <span class="card-play"><Play :size="19" fill="currentColor" /></span>
        <span class="duration-badge">{{ duration(media.durationMs) }}</span>
        <span v-if="media.versions > 1" class="version-badge"><Film :size="12" /> {{ media.versions }} 版本</span>
        <span v-if="media.durationMs && media.positionMs" class="card-progress">
          <i :style="{ width: Math.min(100, media.positionMs / media.durationMs * 100) + '%' }" />
        </span>
      </template>
    </div>
    <div class="card-info">
      <strong>{{ media.title }}</strong>
      <div class="card-meta"><span><CalendarDays :size="13" /> {{ date(media.date) }}</span><span>{{ bytes(media.bytes) }}</span></div>
    </div>
  </button>
</template>
