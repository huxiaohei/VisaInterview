import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import { navItems } from '../../../app/features'
import { mockApi } from '../../../test/mockApi'
import { renderApp, renderPage } from '../../../test/render'
import KnowledgePage from '../KnowledgePage'
import { feature } from '../index'

const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }
const URL_A = 'https://www.ustraveldocs.com/cn/zh/business-visa'

const company = {
  id: 'c1',
  type: 'business_statement',
  title: '公司是做什么的',
  content_zh: '【测试】中文口径',
  content_en: '[test] statement',
  updated_at: '2026-12-07T08:00:00Z',
}
const unverified = {
  id: 'p1',
  category: 'materials',
  content: '【测试】护照有效期要求',
  source_url: URL_A,
  verified_at: null,
  updated_at: '2026-12-07T08:00:00Z',
}
const verified = {
  id: 'p2',
  category: 'fees_timing',
  content: '【测试】签证申请费',
  source_url: URL_A,
  verified_at: '2026-12-06T03:00:00Z',
  updated_at: '2026-12-06T03:00:00Z',
}

function page<T>(items: T[]) {
  return { body: { items, total: items.length } }
}

function base(extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/knowledge/company-entries': page([company]),
    'GET /api/knowledge/policy-entries': page([unverified, verified]),
    ...extra,
  })
}

async function openPolicyTab() {
  const user = userEvent.setup()
  await user.click(await screen.findByRole('tab', { name: /政策条目/ }))
  await screen.findByText('【测试】护照有效期要求')
  return user
}

test('导航里有"资料库"，页面有两个标签', async () => {
  expect(navItems([feature]).map((n) => n.label)).toEqual(['资料库'])
  base()
  renderApp({ features: [feature], route: '/knowledge' })
  expect(await screen.findByRole('tab', { name: /公司资料/ })).toBeInTheDocument()
  expect(screen.getByRole('tab', { name: /政策条目/ })).toBeInTheDocument()
  expect(await screen.findByText('公司是做什么的')).toBeInTheDocument()
  expect(screen.getAllByText('业务口径').length).toBeGreaterThan(0)
})

test('新增公司资料', async () => {
  const { calls } = base({
    'POST /api/knowledge/company-entries': { status: 201, body: { ...company, id: 'c2' } },
  })
  renderPage(<KnowledgePage />)
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: /新增公司资料/ }))
  const dialog = await screen.findByRole('dialog')
  await user.click(within(dialog).getByRole('radio', { name: '常见问题' }))
  await user.type(within(dialog).getByLabelText('标题'), '注意事项')
  await user.type(within(dialog).getByLabelText('中文内容'), '【测试】内容')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  await waitFor(() =>
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
      type: 'faq',
      title: '注意事项',
      content_zh: '【测试】内容',
      content_en: '',
    }),
  )
})

test('政策条目列表一眼能看出哪些未核实', async () => {
  base()
  renderPage(<KnowledgePage />)
  await openPolicyTab()
  expect(screen.getByText(/共 2 条，其中 1 条未核实/)).toBeInTheDocument()
  const unverifiedRow = screen.getByText('【测试】护照有效期要求').closest('tr')!
  expect(within(unverifiedRow).getByText('未核实')).toBeInTheDocument()
  expect(within(unverifiedRow).getByRole('button', { name: '标为已核实' })).toBeInTheDocument()
  const verifiedRow = screen.getByText('【测试】签证申请费').closest('tr')!
  expect(within(verifiedRow).getByText(/已核实 2026-12-06/)).toBeInTheDocument()
  expect(within(verifiedRow).queryByRole('button', { name: '标为已核实' })).toBeNull()
  expect(within(verifiedRow).getByRole('link')).toHaveAttribute('href', URL_A)
})

test('标为已核实', async () => {
  const { calls } = base({
    'POST /api/knowledge/policy-entries/p1/verify': {
      body: { ...unverified, verified_at: '2026-12-07T09:00:00Z' },
    },
  })
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  await user.click(screen.getByRole('button', { name: '标为已核实' }))
  await waitFor(() =>
    expect(calls.some((c) => c.path === '/api/knowledge/policy-entries/p1/verify')).toBe(true),
  )
})

test('不填来源链接或不是网址时不能保存', async () => {
  const { calls } = base()
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  await user.click(screen.getByRole('button', { name: /新增政策条目/ }))
  const dialog = await screen.findByRole('dialog')
  await user.click(within(dialog).getByRole('radio', { name: '材料要求' }))
  await user.type(within(dialog).getByLabelText('内容'), '【测试】新条目')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  expect(await within(dialog).findByText(/来源链接必须填写/)).toBeInTheDocument()

  await user.type(within(dialog).getByLabelText('来源链接'), 'travel.state.gov')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  expect(await within(dialog).findByText(/不是合法网址/)).toBeInTheDocument()
  expect(calls.filter((c) => c.method === 'POST')).toEqual([])
})

test('后端拒绝时显示后端返回的中文信息', async () => {
  base({
    'POST /api/knowledge/policy-entries': {
      status: 422,
      body: { code: 'validation_error', message: '来源链接不是合法网址，应以 http:// 或 https:// 开头并带域名' },
    },
  })
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  await user.click(screen.getByRole('button', { name: /新增政策条目/ }))
  const dialog = await screen.findByRole('dialog')
  await user.click(within(dialog).getByRole('radio', { name: '材料要求' }))
  await user.type(within(dialog).getByLabelText('内容'), '【测试】新条目')
  await user.type(within(dialog).getByLabelText('来源链接'), 'https://a.b/c')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  expect(await within(dialog).findByText(/应以 http:\/\/ 或 https:\/\/ 开头并带域名/)).toBeInTheDocument()
})

test('编辑已核实的条目时提示会变回未核实，并用 PUT 保存', async () => {
  const { calls } = base({
    'PUT /api/knowledge/policy-entries/p2': { body: { ...verified, verified_at: null } },
  })
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  const row = screen.getByText('【测试】签证申请费').closest('tr')!
  await user.click(within(row).getByRole('button', { name: /编\s*辑/ }))
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/会变回未核实/)).toBeInTheDocument()
  await user.type(within(dialog).getByLabelText('内容'), '（改）')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  await waitFor(() =>
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      category: 'fees_timing',
      content: '【测试】签证申请费（改）',
      source_url: URL_A,
    }),
  )
})

test('删除政策条目要先确认', async () => {
  const { calls } = base({ 'DELETE /api/knowledge/policy-entries/p1': { status: 204 } })
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  const row = screen.getByText('【测试】护照有效期要求').closest('tr')!
  await user.click(within(row).getByRole('button', { name: /^删\s*除$/ }))
  expect(calls.some((c) => c.method === 'DELETE')).toBe(false)
  await user.click(await screen.findByRole('button', { name: /确认删除/ }))
  await waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true))
})

test('导入初始条目后显示结果', async () => {
  const { calls } = base({
    'POST /api/knowledge/seed/import': { body: { created: 30, updated: 0, skipped: 0 } },
  })
  renderPage(<KnowledgePage />)
  const user = await openPolicyTab()
  await user.click(screen.getByRole('button', { name: /导入初始条目/ }))
  await user.click(await screen.findByRole('button', { name: /开始导入/ }))
  expect(await screen.findByText(/新建 30 条/)).toBeInTheDocument()
  expect(calls.some((c) => c.path === '/api/knowledge/seed/import')).toBe(true)
})
