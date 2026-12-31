import { createRouter, createWebHashHistory } from 'vue-router'
import LibraryView from './views/LibraryView.vue'
import WatchView from './views/WatchView.vue'
import SyncView from './views/SyncView.vue'

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/videos' },
    { path: '/videos', component: LibraryView, props: { kind: 'video' } },
    { path: '/photos', component: LibraryView, props: { kind: 'photo' } },
    { path: '/watch/:id', component: WatchView },
    { path: '/sync', component: SyncView },
    { path: '/:pathMatch(.*)*', redirect: '/videos' },
  ],
  scrollBehavior(to, from, saved) {
    if (saved) return saved
    return to.path === from.path ? false : { top: 0 }
  },
})
