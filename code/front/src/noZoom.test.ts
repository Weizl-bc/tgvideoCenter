import { describe, expect, it } from 'vitest'
import { installNoZoom } from './noZoom'

describe('移动端禁用放大', () => {
  it('阻止双指缩放与 Safari 手势缩放，保留单指滚动', () => {
    const cleanup = installNoZoom(document)
    try {
      for (const name of ['gesturestart', 'gesturechange', 'gestureend']) {
        const event = new Event(name, { cancelable: true })
        document.dispatchEvent(event)
        expect(event.defaultPrevented).toBe(true)
      }
      const single = new Event('touchmove', { cancelable: true }) as TouchEvent
      Object.defineProperty(single, 'touches', { value: [{}] })
      document.dispatchEvent(single)
      expect(single.defaultPrevented).toBe(false)

      const pinch = new Event('touchmove', { cancelable: true }) as TouchEvent
      Object.defineProperty(pinch, 'touches', { value: [{}, {}] })
      document.dispatchEvent(pinch)
      expect(pinch.defaultPrevented).toBe(true)
    } finally {
      cleanup()
    }
  })
})
