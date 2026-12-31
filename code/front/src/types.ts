export type MediaKind = 'video' | 'photo'
export type MessageStatus = 'downloaded' | 'missing' | 'downloading' | 'queued' | 'failed' | 'review'
export interface Media {
  id: string
  kind: MediaKind
  title: string
  caption: string
  bytes: number
  date: string | null
  durationMs: number | null
  width: number | null
  height: number | null
  codec: string | null
  version: string
  positionMs: number
  completed: boolean
  versions: number
  cover: string
}
export interface MediaDetail extends Media {
  groupTitle?: string | null
  related: Media[]
  previousId: string | null
  nextId: string | null
  previousVersion?: string | null
  nextVersion?: string | null
}
export interface Page<T> {
  total: number
  fileCount?: number
  page: number
  pageSize: number
  items: T[]
}
export interface Message {
  id: string
  channelId: string
  mediaId: string
  kind: MediaKind
  date: string | null
  caption: string
  name: string | null
  bytes: number | null
  status: MessageStatus
  fileId: string | null
  reason: string | null
  candidates: { id: string; title: string; bytes: number }[]
}
export interface Job {
  id: string
  type: string
  status: 'queued' | 'running' | 'waiting' | 'paused' | 'finished' | 'failed'
  snapshotId: string | null
  error: string | null
  retryAt: string | null
  total: number
  completed: number
  failed: number
  review: number
  remaining: number
  scanned?: number | null
  current: { messageId: string; receivedBytes: number; totalBytes: number | null; bytesPerSecond: number | null } | null
  items?: { id: string; status: string; attempts: number; error: string | null }[]
}
export interface SiteState {
  volume: { online: boolean; reason: string | null }
  lastScan: string | null
  mediaRevision: string | null
  scanning: boolean
  storageWarning: boolean
  channel: { snapshotId: string | null; title: string; lastSync: string | null; counts: Record<string, number> }
  legacy: {
    owned: boolean
    running: boolean
    url: string | null
    lastSeen: string | null
    task: { active: boolean; mounted: boolean; percent: number | null; speed: number | null; done: number | null; total: number | null } | null
  }
  activeJob: Job | null
  latestJob: Job | null
}
