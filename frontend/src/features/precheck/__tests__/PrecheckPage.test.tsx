import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import type { components } from '../../../api/schema'
import { mockApi } from '../../../test/mockApi'
import { renderApp } from '../../../test/render'
import { feature } from '../index'

type PrecheckOut = components['schemas']['PrecheckOut']

const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }
const aCase = { body: { id: 'c1', applicant_name: '林晓雯', status: 'collecting' } }
const withSheet = { body: { sheet: { id: 's1', version: 1 }, stale: false } }
const MARKDOWN = `# 材料预检报告

> **仅供参考**。本报告由 AI 生成。

## 概览

| 序号 | 问题 | 等级 |
|---|---|---|
| 1 | 停留天数不一致 | 高 |

## 高风险

### 1. 停留天数不一致

- **处理建议（修改材料）**：向公司和邀请方核实实际行程。
`

function aReport(over: Partial<PrecheckOut> = {}): PrecheckOut {
  return {
    id: 'r1',
    case_id: 'c1',
    version: 1,
    status: 'done',
    error: null,
    created_at: '2026-12-08T02:00:00Z',
    finished_at: '2026-12-08T02:02:00Z',
    fact_sheet_version: 1,
    issue_counts: { high: 1, medium: 0, low: 0 },
    note: '',
    markdown: MARKDOWN,
    issues: [],
    stale: false,
    ...over,
  }
}
const pending = (over: Partial<PrecheckOut> = {}) =>
  aReport({
    status: 'pending',
    markdown: '',
    finished_at: null,
    fact_sheet_version: null,
    issue_counts: { high: 0, medium: 0, low: 0 },
    ...over,
  })

const open = () => renderApp({ features: [feature], route: '/cases/c1/precheck' })

test('没有事实底稿时不能开始预检', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/facts': { body: { sheet: null, stale: false } },
    'GET /api/precheck/reports': { body: { items: [], total: 0 } },
  })
  open()
  expect(await screen.findByText(/还没有事实底稿/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '开始预检' })).toBeDisabled()
})

test('开始预检：显示进行中，完成后渲染报告并可下载 PDF', async () => {
  let reports: PrecheckOut[] = []
  let polls = 0
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/facts': withSheet,
    'GET /api/precheck/reports': () => ({ body: { items: reports, total: reports.length } }),
    'POST /api/precheck/reports': () => {
      reports = [pending()]
      return { status: 201, body: reports[0] }
    },
    'GET /api/precheck/reports/r1': () => {
      polls += 1
      if (polls >= 2) reports = [aReport()]
      return { body: reports[0] }
    },
  })
  open()
  const user = userEvent.setup()
  await waitFor(() => expect(screen.getByRole('button', { name: '开始预检' })).toBeEnabled())
  await user.type(screen.getByPlaceholderText(/补充说明/), '签证照片下周补')
  await user.click(screen.getByRole('button', { name: '开始预检' }))

  expect(await screen.findByText(/正在生成预检报告/)).toBeInTheDocument()
  expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
    case_id: 'c1',
    note: '签证照片下周补',
  })

  // 完成后：Markdown 渲染成标题、表格
  expect(
    await screen.findByRole('heading', { name: '1. 停留天数不一致' }, { timeout: 8000 }),
  ).toBeInTheDocument()
  expect(screen.getByText('仅供参考').tagName).toBe('STRONG')
  const table = screen.getByRole('table')
  expect(within(table).getByText('停留天数不一致')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /下载 PDF/ })).toHaveAttribute(
    'href',
    '/api/precheck/reports/r1/pdf',
  )
  await waitFor(() => expect(screen.getByRole('button', { name: '重新预检' })).toBeEnabled())
  // 完成时后端发了通知、推进了个案状态：铃铛刷新
  await waitFor(() =>
    expect(calls.filter((c) => c.path === '/api/notifications').length).toBeGreaterThan(1),
  )
})

test('预检失败时显示原因', async () => {
  const failed = aReport({
    status: 'failed',
    markdown: '',
    error: '模型没有生成出可用的报告，请稍后重新预检。',
  })
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/facts': withSheet,
    'GET /api/precheck/reports': { body: { items: [failed], total: 1 } },
    'GET /api/precheck/reports/r1': { body: failed },
  })
  open()
  expect(await screen.findByText(/模型没有生成出可用的报告/)).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /下载 PDF/ })).not.toBeInTheDocument()
})

test('旧报告保留，可以切换查看；事实底稿更新后提示重新预检', async () => {
  const second = aReport({ id: 'r2', version: 2, markdown: '## 第二次的报告', stale: true })
  const first = aReport({ markdown: '## 第一次的报告' })
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/facts': withSheet,
    'GET /api/precheck/reports': { body: { items: [second, first], total: 2 } },
    'GET /api/precheck/reports/r2': { body: second },
    'GET /api/precheck/reports/r1': { body: first },
  })
  open()
  // 默认看最新的
  expect(await screen.findByRole('heading', { name: '第二次的报告' })).toBeInTheDocument()
  expect(screen.getByText(/事实底稿已经更新/)).toBeInTheDocument()
  await userEvent.setup().click(screen.getByText(/第 1 次/))
  expect(await screen.findByRole('heading', { name: '第一次的报告' })).toBeInTheDocument()
})
