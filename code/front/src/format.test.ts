import { describe, expect, it } from 'vitest'
import { bytes, duration, date } from './format'
import { query } from './api'

describe('媒体格式', () => {
  it('格式化大小和时长', () => {
    expect(bytes(1048576)).toBe('1.0 MiB')
    expect(bytes(null)).toBe('大小未知')
    expect(duration(3661000)).toBe('1:01:01')
    expect(date(null)).toBe('时间未知')
  })
  it('保留有效查询并省略空筛选', () => {
    expect(query({ page: 2, q: '样本', continueWatching: false })).toBe('page=2&q=%E6%A0%B7%E6%9C%AC')
  })
})
