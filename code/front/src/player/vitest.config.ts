import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

// Run from code/front with: vitest run --config src/player/vitest.config.ts src/player
export default defineConfig({
  plugins: [vue()],
  test: { environment: 'jsdom' },
})
