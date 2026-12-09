import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import { mockApi } from '../../test/mockApi'
import { renderApp } from '../../test/render'
import { buildRoutes } from '../router'
import type { FeatureDef } from '../features'

const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }

const demoFeature: FeatureDef = {
  id: 'demo',
  routes: [{ path: 'demo', element: <div>演示页面内容</div> }],
  nav: [{ label: '演示', path: '/demo', order: 10 }],
}

function navLabels() {
  return within(screen.getByRole('navigation', { name: '主导航' }))
    .getAllByRole('menuitem')
    .map((el) => el.textContent)
}

test('不用登录直接进首页，导航含功能模块声明的项，点击可进入', async () => {
  const { calls } = mockApi({ 'GET /api/notifications': noNotifications })
  const { router } = renderApp({ features: [demoFeature] })
  expect(await screen.findByText('暂无个案')).toBeInTheDocument()
  expect(router.state.location.pathname).toBe('/')
  expect(navLabels()).toEqual(['首页', '演示'])
  expect(calls.some((c) => c.path.startsWith('/api/auth'))).toBe(false)
  await userEvent.setup().click(screen.getByRole('menuitem', { name: '演示' }))
  expect(await screen.findByText('演示页面内容')).toBeInTheDocument()
})

test('页面上没有登录、退出和用户管理', async () => {
  mockApi({ 'GET /api/notifications': noNotifications })
  const { router } = renderApp({ route: '/login' })
  expect(await screen.findByText('页面不存在')).toBeInTheDocument()
  expect(router.state.location.pathname).toBe('/login')
  expect(screen.queryByRole('button', { name: /退\s*出/ })).not.toBeInTheDocument()
  expect(screen.queryByText('用户管理')).not.toBeInTheDocument()
})

test('功能模块可以用 index 路由替换默认首页', async () => {
  mockApi({ 'GET /api/notifications': noNotifications })
  const cases: FeatureDef = { id: 'cases', routes: [{ index: true, element: <div>个案列表</div> }] }
  renderApp({ features: [cases] })
  expect(await screen.findByText('个案列表')).toBeInTheDocument()
  expect(screen.queryByText('暂无个案')).not.toBeInTheDocument()
})

test('两个功能模块都声明首页时报错并指出是哪两个', () => {
  const a: FeatureDef = { id: 'cases', routes: [{ index: true, element: <div /> }] }
  const b: FeatureDef = { id: 'other', routes: [{ index: true, element: <div /> }] }
  expect(() => buildRoutes([a, b])).toThrow(/cases.+other/)
})

test('铃铛显示未读数，点击后标为已读', async () => {
  let unread = true
  const item = () => ({
    id: 'n1', kind: 'example.done', title: '示范任务已完成', body: '摘要已生成',
    link: '/demo', case_id: null, read_at: unread ? null : '2026-12-07T10:00:00Z',
    created_at: '2026-12-07T09:00:00Z',
  })
  const { calls } = mockApi({
    'GET /api/notifications': () => ({
      body: { items: [item()], total: 1, unread_count: unread ? 1 : 0 },
    }),
    'POST /api/notifications/n1/read': () => {
      unread = false
      return { status: 204 }
    },
  })
  const { router } = renderApp({ features: [demoFeature] })
  const bell = await screen.findByRole('button', { name: /通知/ })
  await waitFor(() => expect(bell).toHaveAccessibleName('通知，1 条未读'))

  const user = userEvent.setup()
  await user.click(bell)
  await user.click(await screen.findByText('示范任务已完成'))

  await waitFor(() => expect(calls.some((c) => c.path === '/api/notifications/n1/read')).toBe(true))
  await waitFor(() => expect(router.state.location.pathname).toBe('/demo'))
  await waitFor(() => expect(bell).toHaveAccessibleName('通知，没有未读'))
})
