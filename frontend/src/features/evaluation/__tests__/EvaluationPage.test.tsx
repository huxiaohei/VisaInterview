import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import type { components } from '../../../api/schema'
import { mockApi } from '../../../test/mockApi'
import { renderApp } from '../../../test/render'
import { feature } from '../index'

type EvaluationOut = components['schemas']['EvaluationOut']

const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }
const aCase = { body: { id: 'c1', applicant_name: '林晓雯', status: 'simulating' } }
const MARKDOWN = `# 模拟面签评估报告

> **仅供参考**。本报告由 AI 生成。

## 一、总体结论：需要重点辅导

## 二、各维度评价

| 维度 | 评价 | 说明 |
|---|---|---|
| 事实一致性 | 需改进 | 有 1 处不一致 |

## 四、逐题点评

### 第 1 题（行程）

> **面试官**：你打算在美国待多久？
>
> **你**：一个星期左右吧。

- **更好的说法**：3 月 14 日出发，4 月 4 日回国。
`

function aReport(over: Partial<EvaluationOut> = {}): EvaluationOut {
  return {
    id: 'e1',
    session_id: 's1',
    case_id: 'c1',
    version: 1,
    status: 'done',
    error: null,
    created_at: '2026-12-08T02:00:00Z',
    finished_at: '2026-12-08T02:00:40Z',
    conclusion: 'needs_coaching',
    conclusion_label: '需要重点辅导',
    language: 'zh',
    based_on_ds160: false,
    markdown: MARKDOWN,
    summary: {
      conclusion: 'needs_coaching',
      conclusion_label: '需要重点辅导',
      dimensions: [
        {
          key: 'fact_consistency',
          label: '事实一致性',
          rating: 'poor',
          rating_label: '需改进',
          note: '有 1 处不一致',
        },
        {
          key: 'company_line',
          label: '公司口径',
          rating: 'not_evaluated',
          rating_label: '未评估',
          note: '未评估（资料库暂无公司口径）',
        },
      ],
      inconsistency_count: 1,
      risky_statement_count: 0,
      practice_categories: [{ key: 'itinerary', label: '行程' }],
    },
    ...over,
  }
}
const pending = (over: Partial<EvaluationOut> = {}) =>
  aReport({
    status: 'pending',
    markdown: '',
    finished_at: null,
    conclusion: null,
    conclusion_label: null,
    summary: null,
    ...over,
  })

const open = (route = '/cases/c1/interview/s1/report') => renderApp({ features: [feature], route })

test('打开某一场的报告页：没有报告时自动发起，生成完渲染报告并可下载 PDF', async () => {
  let current = pending()
  let polls = 0
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'POST /api/evaluation/reports': () => ({ body: current }),
    'GET /api/evaluation/reports': () => ({ body: { items: [current], total: 1 } }),
    'GET /api/evaluation/reports/e1': () => {
      polls += 1
      if (polls >= 2) current = aReport()
      return { body: current }
    },
  })
  open()
  expect(await screen.findByText(/正在生成评估报告/)).toBeInTheDocument()
  expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ session_id: 's1' })
  expect(screen.getByRole('button', { name: '重新生成' })).toBeDisabled()

  // 完成后：结论和各维度的标签，Markdown 渲染成标题、表格、引用
  expect(
    await screen.findByRole('heading', { name: '第 1 题（行程）' }, { timeout: 8000 }),
  ).toBeInTheDocument()
  expect(screen.getByText('需要重点辅导')).toBeInTheDocument()
  expect(screen.getByText('与事实底稿不一致 1 处')).toBeInTheDocument()
  expect(screen.getByText('公司口径：未评估')).toBeInTheDocument()
  expect(screen.getByText('仅供参考').tagName).toBe('STRONG')
  expect(within(screen.getByRole('table')).getByText('有 1 处不一致')).toBeInTheDocument()
  expect(screen.getByText(/一个星期左右吧。/).closest('blockquote')).not.toBeNull()
  expect(screen.getByRole('link', { name: /下载 PDF/ })).toHaveAttribute(
    'href',
    '/api/evaluation/reports/e1/pdf',
  )
  await waitFor(() => expect(screen.getByRole('button', { name: '重新生成' })).toBeEnabled())
  // 完成时后端发了通知：铃铛刷新
  await waitFor(() =>
    expect(calls.filter((c) => c.path === '/api/notifications').length).toBeGreaterThan(1),
  )
})

test('从个案页进来：看最近一场正常结束的仿真面试；没有时给出提示', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/evaluation/latest': { body: { session_id: 's1', evaluation: null } },
    'POST /api/evaluation/reports': { body: aReport() },
    'GET /api/evaluation/reports': { body: { items: [aReport()], total: 1 } },
    'GET /api/evaluation/reports/e1': { body: aReport() },
  })
  const view = open('/cases/c1/evaluation')
  expect(await screen.findByRole('heading', { name: '第 1 题（行程）' })).toBeInTheDocument()
  view.unmount()

  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/evaluation/latest': { body: { session_id: null, evaluation: null } },
  })
  open('/cases/c1/evaluation')
  expect(await screen.findByText(/还没有正常结束的仿真模式面试/)).toBeInTheDocument()
  expect(screen.getAllByRole('link', { name: '模拟面签' })[0]).toHaveAttribute(
    'href',
    '/cases/c1/interview',
  )
  expect(calls.some((c) => c.method === 'POST')).toBe(false)
})

test('训练模式的场次：显示后端的中文原因', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'POST /api/evaluation/reports': {
      status: 409,
      body: { code: 'conflict', message: '训练模式不出评估报告，只有仿真模式的面试有。' },
    },
  })
  open()
  expect(await screen.findByText(/训练模式不出评估报告/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '重新生成' })).not.toBeInTheDocument()
})

test('生成失败时显示原因；重新生成后旧报告保留，可以切换查看', async () => {
  const failed = aReport({
    status: 'failed',
    markdown: '',
    summary: null,
    conclusion: null,
    conclusion_label: null,
    error: '模型没有生成出可用的评估报告，请稍后重新生成。',
  })
  const second = aReport({ id: 'e2', version: 2, markdown: '## 第二次的报告' })
  let items = [failed]
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'POST /api/evaluation/reports': (call: { body?: unknown }) => {
      if ((call.body as { regenerate?: boolean })?.regenerate) {
        items = [second, failed]
        return { body: second }
      }
      return { body: failed }
    },
    'GET /api/evaluation/reports': () => ({ body: { items, total: items.length } }),
    'GET /api/evaluation/reports/e1': { body: failed },
    'GET /api/evaluation/reports/e2': { body: second },
  })
  open()
  expect(await screen.findByText(/模型没有生成出可用的评估报告/)).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: /下载 PDF/ })).not.toBeInTheDocument()

  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: '重新生成' }))
  expect(await screen.findByRole('heading', { name: '第二次的报告' })).toBeInTheDocument()
  expect(calls.filter((c) => c.method === 'POST').at(-1)?.body).toEqual({
    session_id: 's1',
    regenerate: true,
  })
  await user.click(await screen.findByText(/第 1 次/))
  expect(await screen.findByText(/模型没有生成出可用的评估报告/)).toBeInTheDocument()
})
