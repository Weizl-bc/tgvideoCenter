import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import Pagination from './Pagination.vue'

describe('分页组件', () => {
  it('支持快速跳转首页、末页、中间页和前后跳 5 页', async () => {
    const wrapper = mount(Pagination, {
      props: { page: 33, size: 24, total: 24 * 65, sizes: [24, 48, 96] },
    })
    expect(wrapper.findAll('.page-chip').map(node => node.text())).toEqual(['1', '32', '33', '34', '65'])
    expect(wrapper.get('.page-chip.active').text()).toBe('33')

    await wrapper.get('[aria-label="第一页"]').trigger('click')
    await wrapper.get('[aria-label="最后一页"]').trigger('click')
    await wrapper.get('[aria-label="向前跳 5 页"]').trigger('click')
    await wrapper.get('[aria-label="向后跳 5 页"]').trigger('click')
    await wrapper.get('[aria-label="第 34 页"]').trigger('click')
    expect(wrapper.emitted('page')).toEqual([[1], [65], [28], [38], [34]])

    const input = wrapper.get('[aria-label="跳转页码"]')
    await input.setValue('18')
    await wrapper.get('form.page-jump').trigger('submit')
    await input.setValue('999')
    await wrapper.get('form.page-jump').trigger('submit')
    await input.setValue('abc')
    await wrapper.get('form.page-jump').trigger('submit')
    expect(wrapper.emitted('page')?.slice(-2)).toEqual([[18], [65]])
    wrapper.unmount()
  })

  it('总页数较少时完整列出页码', () => {
    const wrapper = mount(Pagination, {
      props: { page: 2, size: 24, total: 100, sizes: [24, 48, 96] },
    })
    expect(wrapper.findAll('.page-chip').map(node => node.text())).toEqual(['1', '2', '3', '4', '5'])
    expect(wrapper.findAll('.page-gap')).toHaveLength(0)
    wrapper.unmount()
  })
})
