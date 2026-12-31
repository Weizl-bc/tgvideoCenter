// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SelectBox from './SelectBox.vue'

describe('选择框', () => {
  it('勾选时发出选择并绘制白色勾形路径', async () => {
    const wrapper = mount(SelectBox, { props: { checked: false, label: '选择消息' } })
    await wrapper.get('input').setValue(true)
    expect(wrapper.emitted('change')).toEqual([[true]])
    await wrapper.setProps({ checked: true })
    expect(wrapper.get('.check-paint').classes()).toContain('checked')
    expect(wrapper.get('svg path').attributes('d')).toContain('L')
    wrapper.unmount()
  })
  it('半选显示横线并设置原生半选状态', () => {
    const wrapper = mount(SelectBox, { props: { checked: false, mixed: true, label: '选择本页' } })
    expect((wrapper.get('input').element as HTMLInputElement).indeterminate).toBe(true)
    expect(wrapper.get('svg path').attributes('d')).toBe('M3 8h10')
    wrapper.unmount()
  })
})
