export function bytes(value: number | null | undefined): string {
  if (value == null || value <= 0) return '大小未知'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1)
  return (value / 1024 ** index).toFixed(index ? 1 : 0) + ' ' + units[index]
}

export function duration(ms: number | null | undefined): string {
  if (!ms || ms < 0) return '—'
  const seconds = Math.floor(ms / 1000)
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds % 3600 / 60)
  return (hours ? hours + ':' + String(minutes).padStart(2, '0') : String(minutes)) + ':' + String(seconds % 60).padStart(2, '0')
}

export function date(value: string | null | undefined): string {
  if (!value) return '时间未知'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return '时间未知'
  return new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(parsed)
}

export function dateTime(value: string | null | undefined): string {
  if (!value) return '尚无记录'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? '尚无记录' : parsed.toLocaleString('zh-CN', { hour12: false })
}

export const statusLabel: Record<string, string> = {
  downloaded: '已下载', missing: '未下载', downloading: '下载中', queued: '排队中',
  failed: '下载失败', review: '待核对', running: '运行中', waiting: '等待中',
  paused: '已暂停', finished: '已结束', success: '成功', skipped: '已存在',
}
