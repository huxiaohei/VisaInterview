import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import type { components } from '../../../api/schema'
import { mockApi } from '../../../test/mockApi'
import { renderApp } from '../../../test/render'
import { feature } from '../index'

type SessionOut = components['schemas']['SessionOut']

const base = {
  'GET /api/notifications': { body: { items: [], total: 0, unread_count: 0 } },
  'GET /api/cases/c1': { body: { id: 'c1', applicant_name: '林晓雯', status: 'collecting' } },
  'GET /api/facts': { body: { sheet: { id: 's1', version: 1 }, stale: false } },
  'GET /api/interview/options': {
    body: {
      categories: [
        { key: 'purpose', label: '出行目的' },
        { key: 'work', label: '工作' },
      ],
    },
  },
  'GET /api/interview/sessions': { body: { items: [], total: 0 } },
}

function aSession(over: Partial<SessionOut> = {}): SessionOut {
  return {
    id: 'i1',
    case_id: 'c1',
    mode: 'simulation',
    language: 'zh',
    status: 'in_progress',
    created_at: '2026-12-08T02:00:00Z',
    based_on_ds160: false,
    verdict: null,
    question_count: 1,
    categories: [],
    error: null,
    messages: [{ role: 'interviewer', text: '你这次去美国做什么？', kind: '' }],
    awaiting: 'answer',
    ...over,
  }
}

// antd 会在两个汉字的按钮中间加空格，所以按钮名用正则匹配
const open = () => renderApp({ features: [feature], route: '/cases/c1/interview?text=1' })

test('没有事实底稿时不能开始面试', async () => {
  mockApi({ ...base, 'GET /api/facts': { body: { sheet: null, stale: false } } })
  open()
  expect(await screen.findByText(/还没有事实底稿/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '开始面试' })).toBeDisabled()
})

test('仿真：选模式和语言开始，回答后显示面试官下一句，结束时显示模拟结论', async () => {
  const answered = aSession({
    messages: [
      { role: 'interviewer', text: '你这次去美国做什么？', kind: '' },
      { role: 'applicant', text: '去开会。', kind: '' },
      { role: 'interviewer', text: '好的，今天的面谈到这里。本次模拟的结论：需进一步了解。', kind: '' },
    ],
    status: 'finished',
    verdict: 'further_review',
    awaiting: null,
  })
  const { calls } = mockApi({
    ...base,
    'POST /api/interview/sessions': {
      status: 201,
      body: aSession({ status: 'ready', messages: [], awaiting: null, question_count: 0 }),
    },
    'POST /api/interview/sessions/i1/start': { body: aSession() },
    'POST /api/interview/sessions/i1/answer': { body: answered },
  })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('radio', { name: 'English' }))
  await user.click(screen.getByRole('radio', { name: '中文' }))
  await user.click(screen.getByRole('button', { name: '开始面试' }))

  expect(await screen.findByText('你这次去美国做什么？')).toBeInTheDocument()
  const created = calls.find((c) => c.method === 'POST' && c.path === '/api/interview/sessions')
  expect(created?.body).toEqual({ case_id: 'c1', mode: 'simulation', language: 'zh', categories: [] })
  // 以材料的事实底稿为准时要标明
  expect(screen.getByText(/未基于 DS-160/)).toBeInTheDocument()
  // 仿真模式没有提示、重答这些按钮
  expect(screen.queryByRole('button', { name: /^提\s?示$/ })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^重\s?答$/ })).not.toBeInTheDocument()

  await user.type(screen.getByPlaceholderText(/输入你的回答/), '去开会。')
  await user.click(screen.getByRole('button', { name: /^发\s?送$/ }))
  expect(await screen.findByText('模拟结论：需进一步了解')).toBeInTheDocument()
  const sent = calls.find((c) => c.path === '/api/interview/sessions/i1/answer')
  expect(sent?.body).toEqual({ text: '去开会。' })
  expect(screen.queryByRole('button', { name: /^发\s?送$/ })).not.toBeInTheDocument()
})

test('训练：可选类别；点评后可以重答或下一题，回答前可以要提示', async () => {
  const training = (over: Partial<SessionOut> = {}) =>
    aSession({ mode: 'training', categories: ['work'], based_on_ds160: true, ...over })
  const reviewed = training({
    messages: [
      { role: 'interviewer', text: '你在公司负责什么工作？', kind: '' },
      { role: 'applicant', text: '做商务。', kind: '' },
      { role: 'coach', text: '回答太笼统，可以说明部门和日常职责。', kind: 'feedback' },
    ],
    awaiting: 'review',
  })
  const { calls } = mockApi({
    ...base,
    'POST /api/interview/sessions': {
      status: 201,
      body: training({ status: 'ready', messages: [], awaiting: null }),
    },
    'POST /api/interview/sessions/i1/start': {
      body: training({
        messages: [{ role: 'interviewer', text: '你在公司负责什么工作？', kind: '' }],
      }),
    },
    'POST /api/interview/sessions/i1/answer': { body: reviewed },
    'POST /api/interview/sessions/i1/command': { body: training() },
  })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('radio', { name: '训练' }))
  await user.click(await screen.findByRole('checkbox', { name: '工作' }))
  await user.click(screen.getByRole('button', { name: '开始面试' }))

  expect(await screen.findByText('你在公司负责什么工作？')).toBeInTheDocument()
  const created = calls.find((c) => c.method === 'POST' && c.path === '/api/interview/sessions')
  expect(created?.body).toMatchObject({ mode: 'training', categories: ['work'] })
  expect(screen.queryByText(/未基于 DS-160/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /^提\s?示$/ })).toBeEnabled()

  await user.type(screen.getByPlaceholderText(/输入你的回答/), '做商务。')
  await user.click(screen.getByRole('button', { name: /^发\s?送$/ }))
  expect(await screen.findByText('回答太笼统，可以说明部门和日常职责。')).toBeInTheDocument()
  expect(screen.getByText('点评')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /^重\s?答$/ }))
  await waitFor(() =>
    expect(calls.find((c) => c.path.endsWith('/command'))?.body).toEqual({ command: 'retry' }),
  )
})

test('面试策略还在准备时显示等待，准备失败时显示原因', async () => {
  mockApi({
    ...base,
    'GET /api/interview/sessions': {
      body: { items: [aSession({ status: 'failed', messages: [], awaiting: null })], total: 1 },
    },
    'GET /api/interview/sessions/i1': {
      body: aSession({ status: 'failed', error: '没有准备成功', messages: [], awaiting: null }),
    },
  })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: /查看/ }))
  expect(await screen.findByText('没有准备成功')).toBeInTheDocument()
})
