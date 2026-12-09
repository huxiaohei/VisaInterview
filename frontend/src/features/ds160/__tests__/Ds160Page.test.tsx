import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'
import type { components } from '../../../api/schema'
import { mockApi } from '../../../test/mockApi'
import { renderApp } from '../../../test/render'
import { feature } from '../index'

type CheckOut = components['schemas']['CheckOut']
type Diff = components['schemas']['Diff']

const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }
const aCase = { body: { id: 'c1', applicant_name: '林晓雯', status: 'prechecked' } }
const withSheet = { body: { sheet: { id: 's1', version: 1, basis: 'materials' }, stale: false } }

function aDiff(over: Partial<Diff> = {}): Diff {
  return {
    id: 'd1',
    key: 'hire_date',
    field: '入职日期（Start Date）',
    ds160_value: '17 AUGUST 2025',
    material_value: '2026-08-17（在职证明）',
    kind: 'mismatch',
    note: '两边相差一年。',
    decision: null,
    correct_value: '',
    inherited: false,
    ...over,
  }
}

function aCheck(over: Partial<CheckOut> = {}): CheckOut {
  const diffs = over.diffs ?? [aDiff()]
  return {
    id: 'k1',
    case_id: 'c1',
    version: 1,
    status: 'done',
    error: null,
    created_at: '2026-12-08T02:00:00Z',
    finished_at: '2026-12-08T02:02:00Z',
    diff_count: diffs.length,
    undecided_count: diffs.filter((d) => !d.decision).length,
    to_fix_count: diffs.filter((d) => d.decision === 'materials').length,
    confirmed_at: null,
    note: '',
    files: [{ id: 'f1', filename: 'ds160.pdf' }],
    is_latest: true,
    fact_sheet_version: 1,
    stale: false,
    form: [
      {
        section: 'Work',
        label: 'Start Date',
        label_zh: '入职日期',
        value: '17 AUGUST 2025',
        key: 'hire_date',
      },
    ],
    form_notes: '',
    markdown: '# DS-160 核对报告\n\n## 概览\n\n共 1 项差异。',
    amendment_text: '',
    summary_status: 'none',
    summary_markdown: '',
    confirmed_fact_sheet_version: null,
    ...over,
    diffs,
  }
}

const open = () => renderApp({ features: [feature], route: '/cases/c1/ds160' })

function baseApi(checks: () => CheckOut[], extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': aCase,
    'GET /api/facts': withSheet,
    'GET /api/ds160/checks': () => ({ body: { items: checks(), total: checks().length } }),
    ...extra,
  })
}

test('没有事实底稿时不能核对', async () => {
  baseApi(() => [], { 'GET /api/facts': { body: { sheet: null, stale: false } } })
  open()
  expect(await screen.findByText(/还没有事实底稿/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '开始核对' })).toBeDisabled()
})

test('上传多个文件并开始核对：显示进行中，完成后列出差异和报告', async () => {
  let checks: CheckOut[] = []
  let polls = 0
  let uploaded = 0
  const { calls } = baseApi(() => checks, {
    'POST /api/files': () => {
      uploaded += 1
      return { status: 201, body: { id: `f${uploaded}`, filename: `p${uploaded}` } }
    },
    'POST /api/ds160/checks': () => {
      checks = [aCheck({ status: 'pending', diffs: [], markdown: '', finished_at: null })]
      return { status: 201, body: checks[0] }
    },
    'GET /api/ds160/checks/k1': () => {
      polls += 1
      if (polls >= 2) checks = [aCheck()]
      return { body: checks[0] }
    },
  })
  const { container } = open()
  const user = userEvent.setup()
  const start = await screen.findByRole('button', { name: '开始核对' })
  expect(start).toBeDisabled() // 还没选文件
  await waitFor(() => expect(screen.getByRole('button', { name: /选择 DS-160 文件/ })).toBeEnabled())

  const input = container.querySelector('input[type="file"]') as HTMLInputElement
  expect(input.accept).toBe('.pdf,.jpg,.jpeg,.png')
  await user.upload(input, [
    new File(['a'], '确认页.png', { type: 'image/png' }),
    new File(['b'], '申请表.pdf', { type: 'application/pdf' }),
  ])
  expect(await screen.findByText('确认页.png')).toBeInTheDocument()
  await user.type(screen.getByPlaceholderText(/留言/), '旅行社昨天发来的草稿')
  await user.click(screen.getByRole('button', { name: '开始核对' }))

  expect(await screen.findByText(/正在读取 DS-160/)).toBeInTheDocument()
  expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/files')).toHaveLength(2)
  expect(calls.find((c) => c.path === '/api/ds160/checks' && c.method === 'POST')?.body).toEqual({
    case_id: 'c1',
    file_ids: ['f1', 'f2'],
    note: '旅行社昨天发来的草稿',
  })

  // 完成后：差异表、报告、下载链接
  const row = (await screen.findByText('入职日期（Start Date）', {}, { timeout: 8000 })).closest('tr')!
  expect(within(row).getByText('17 AUGUST 2025')).toBeInTheDocument()
  expect(within(row).getByText('2026-08-17（在职证明）')).toBeInTheDocument()
  expect(within(row).getByText('信息不一致')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '概览' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /下载 PDF/ })).toHaveAttribute(
    'href',
    '/api/ds160/checks/k1/pdf',
  )
  expect(screen.getByText(/还有 1 项差异没有选择/)).toBeInTheDocument()
  await waitFor(() =>
    expect(calls.filter((c) => c.path === '/api/notifications').length).toBeGreaterThan(1),
  )
})

test('逐项选择会保存；选了以材料为准的进修改清单，可一键复制', async () => {
  let check = aCheck({
    diffs: [aDiff(), aDiff({ id: 'd2', key: 'stay_days', field: '停留时长', kind: 'missing' })],
  })
  const amendment = 'DS-160 修改清单（申请人：林晓雯）\n\n1. 入职日期（Start Date）\n   请改为：2026-08-17'
  const { calls } = baseApi(() => [check], {
    'GET /api/ds160/checks/k1': () => ({ body: check }),
    'PUT /api/ds160/checks/k1/diffs/d1': (call) => {
      const body = call.body as { decision: Diff['decision']; correct_value?: string }
      check = aCheck({
        diffs: [
          aDiff({ decision: body.decision, correct_value: body.correct_value ?? '' }),
          check.diffs[1],
        ],
        amendment_text: body.decision === 'materials' ? amendment : '',
      })
      return { body: check }
    },
  })
  open()
  const user = userEvent.setup()
  // userEvent.setup() 会换掉 navigator.clipboard，所以在它之后再装自己的
  const writeText = vi.fn(async () => {})
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  const row = (await screen.findByText('入职日期（Start Date）')).closest('tr')!
  expect(screen.queryByText('给旅行社的修改清单')).not.toBeInTheDocument()
  await user.click(within(row).getByRole('radio', { name: '以材料为准' }))

  await waitFor(() =>
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ decision: 'materials' }),
  )
  expect(await screen.findByText('给旅行社的修改清单')).toBeInTheDocument()
  expect(screen.getByText(/请改为：2026-08-17/)).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /复制修改清单/ }))
  expect(writeText).toHaveBeenCalledWith(amendment)
  expect(await screen.findByText(/已复制/)).toBeInTheDocument()

  // 可以写明应改成什么
  const input = within(row).getByPlaceholderText(/应改为/)
  await user.type(input, '2026-08-17')
  fireEvent.blur(input)
  await waitFor(() =>
    expect(calls.filter((c) => c.method === 'PUT').at(-1)?.body).toEqual({
      decision: 'materials',
      correct_value: '2026-08-17',
    }),
  )
  expect(screen.getByText(/1 项选了“以材料为准”/)).toBeInTheDocument()
})

test('没有未处理的差异后显示要点摘要，确认属实后提示事实底稿已更新', async () => {
  let check = aCheck({
    diffs: [aDiff({ decision: 'ds160', inherited: true })],
    summary_status: 'done',
    summary_markdown: '## 工作和教育\n\n- 入职日期：2025 年 8 月 17 日',
  })
  const { calls } = baseApi(() => [check], {
    'GET /api/ds160/checks/k1': () => ({ body: check }),
    'POST /api/ds160/checks/k1/confirm': () => {
      check = { ...check, confirmed_at: '2026-12-08T03:00:00Z', confirmed_fact_sheet_version: 2 }
      return { body: check }
    },
  })
  open()
  const user = userEvent.setup()
  expect(await screen.findByRole('heading', { name: '工作和教育' })).toBeInTheDocument()
  expect(screen.getByText('沿用上次的选择')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '已阅读并确认属实' }))
  expect(await screen.findByText(/事实底稿已更新为第 2 版（基于 DS-160）/)).toBeInTheDocument()
  expect(calls.some((c) => c.path === '/api/ds160/checks/k1/confirm')).toBe(true)
  expect(screen.queryByRole('button', { name: '已阅读并确认属实' })).not.toBeInTheDocument()
  // 确认之后不能再改选择
  expect(screen.getByRole('radio', { name: '以材料为准' })).toBeDisabled()
})

test('还有要旅行社修改的差异时不显示要点摘要；摘要失败可以重新生成', async () => {
  let check = aCheck({ diffs: [aDiff({ decision: 'materials' })] })
  baseApi(() => [check], {
    'GET /api/ds160/checks/k1': () => ({ body: check }),
    'POST /api/ds160/checks/k1/summary': () => {
      check = { ...check, summary_status: 'pending' }
      return { body: check }
    },
  })
  const view = open()
  expect(await screen.findByText(/等旅行社改好后重新上传核对/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '已阅读并确认属实' })).not.toBeInTheDocument()
  view.unmount()

  check = aCheck({ diffs: [], summary_status: 'failed' })
  open()
  await userEvent.setup().click(await screen.findByRole('button', { name: '重新生成摘要' }))
  expect(await screen.findByText(/正在生成要点摘要/)).toBeInTheDocument()
})

test('旧的核对记录保留可查看，但只读；失败时显示原因', async () => {
  const second = aCheck({ id: 'k2', version: 2, status: 'failed', error: '上传的文件看起来不是 DS-160', diffs: [] })
  const first = aCheck({ is_latest: false })
  baseApi(() => [second, first], {
    'GET /api/ds160/checks/k2': { body: second },
    'GET /api/ds160/checks/k1': { body: first },
  })
  open()
  expect(await screen.findByText(/上传的文件看起来不是 DS-160/)).toBeInTheDocument()
  await userEvent.setup().click(screen.getByText(/第 1 次/))
  expect(await screen.findByText('入职日期（Start Date）')).toBeInTheDocument()
  expect(screen.getByText(/这是旧的核对记录/)).toBeInTheDocument()
  expect(screen.getByRole('radio', { name: '以材料为准' })).toBeDisabled()
})
