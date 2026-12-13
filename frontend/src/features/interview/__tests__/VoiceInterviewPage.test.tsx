import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, test, vi } from 'vitest'
import type { components } from '../../../api/schema'
import { mockApi } from '../../../test/mockApi'
import { renderApp } from '../../../test/render'
import { feature } from '../index'
import { FakeEngine, FakeSocket, READY } from '../voice/__tests__/fakes'
import * as engineModule from '../voice/engine'

type SessionOut = components['schemas']['SessionOut']

function aSession(over: Partial<SessionOut> = {}): SessionOut {
  return {
    id: 'i1',
    case_id: 'c1',
    mode: 'simulation',
    language: 'zh',
    status: 'ready',
    created_at: '2026-12-08T02:00:00Z',
    based_on_ds160: true,
    verdict: null,
    question_count: 0,
    categories: [],
    error: null,
    messages: [],
    awaiting: null,
    ...over,
  }
}

const base = {
  'GET /api/notifications': { body: { items: [], total: 0, unread_count: 0 } },
  'GET /api/cases/c1': { body: { id: 'c1', applicant_name: '林晓雯', status: 'collecting' } },
  'GET /api/facts': { body: { sheet: { id: 's1', version: 1 }, stale: false } },
  'GET /api/interview/options': { body: { categories: [{ key: 'purpose', label: '出行目的' }] } },
  'GET /api/interview/sessions': { body: { items: [], total: 0 } },
  'GET /api/interview/voice/ping': { body: { ok: true } },
  'GET /api/interview/voice/check': { body: { configured: true, upstream_ms: 35.2 } },
  'POST /api/interview/sessions': { body: aSession() },
  'GET /api/interview/sessions/i1': { body: aSession() },
  'GET /api/interview/sessions/i1/voice': {
    body: {
      recording_file_id: 'f1',
      recording_seconds: 95,
      connections: 1,
      usage: {},
      response_latency: null,
      fallbacks: 0,
    },
  },
}

let engine: FakeEngine
let sockets: FakeSocket[]

beforeEach(() => {
  engine = new FakeEngine()
  sockets = []
  vi.spyOn(engineModule, 'createEngine').mockImplementation(async () => engine)
  vi.stubGlobal(
    'WebSocket',
    class extends FakeSocket {
      url: string
      constructor(url: string) {
        super()
        this.url = url
        sockets.push(this)
      }
    },
  )
})

const open = (route = '/cases/c1/interview') => renderApp({ features: [feature], route })
const button = (name: RegExp | string) => screen.getByRole('button', { name })

/** 从选模式一路走到"开始前请了解"。 */
async function toBrief(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '下一步：检测设备' }))
  await user.click(await screen.findByRole('button', { name: '开始检测' }))
  await screen.findByText(/请对着麦克风说一句话/)
  act(() => engine.mic(2000, 10))
  await screen.findByText('听到你的声音了')
  await user.click(button('播放测试音'))
  expect(engine.beeps).toBe(1)
  await user.click(button('听到了'))
  await screen.findByText(/到服务器 \d+ 毫秒，服务器到语音服务 35.2 毫秒/)
  await user.click(button('下一步'))
  await screen.findByText(/录音告知/)
}

/** 再点开始，接通语音通道。 */
async function toLive(user: ReturnType<typeof userEvent.setup>, ready: Record<string, unknown> = READY) {
  await toBrief(user)
  await user.click(button('开始面试'))
  await waitFor(() => expect(sockets.length).toBe(1))
  act(() => {
    sockets[0].open()
    sockets[0].recv(ready)
  })
  return sockets[0]
}

test('默认是语音版；地址加 ?text=1 是文字版', async () => {
  mockApi(base)
  const first = open()
  expect(await screen.findByRole('button', { name: '下一步：检测设备' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '改用文字版' })).toHaveAttribute('href', '/cases/c1/interview?text=1')
  first.unmount()

  open('/cases/c1/interview?text=1')
  expect(await screen.findByText(/文字版的模拟面签/)).toBeInTheDocument()
})

test('没有事实底稿时不能开始', async () => {
  mockApi({ ...base, 'GET /api/facts': { body: { sheet: null, stale: false } } })
  open()
  expect(await screen.findByText(/还没有事实底稿/)).toBeInTheDocument()
  expect(button('下一步：检测设备')).toBeDisabled()
})

test('检测设备：麦克风和扬声器都确认了才能下一步', async () => {
  const { calls } = mockApi(base)
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: '下一步：检测设备' }))
  expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
    case_id: 'c1',
    mode: 'simulation',
    language: 'zh',
    categories: [],
  })
  expect(button('下一步')).toBeDisabled()
  await user.click(button('开始检测'))
  await screen.findByText(/请对着麦克风说一句话/)
  act(() => engine.mic(100, 50)) // 太轻，不算
  expect(screen.queryByText('听到你的声音了')).not.toBeInTheDocument()
  act(() => engine.mic(2000, 10))
  await screen.findByText('听到你的声音了')
  expect(button('下一步')).toBeDisabled()
  await user.click(button('播放测试音'))
  await user.click(button('听到了'))
  await waitFor(() => expect(button('下一步')).toBeEnabled())
})

test('没有麦克风权限：给出中文说明', async () => {
  mockApi(base)
  vi.spyOn(engineModule, 'createEngine').mockRejectedValue(
    new engineModule.MicError('没有麦克风权限。请在浏览器地址栏左侧允许本页面使用麦克风，然后重新检测。'),
  )
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: '下一步：检测设备' }))
  await user.click(button('开始检测'))
  expect(await screen.findByText(/没有麦克风权限/)).toBeInTheDocument()
  expect(button('下一步')).toBeDisabled()
})

test('语音服务没配置：不能继续，指向文字版', async () => {
  mockApi({ ...base, 'GET /api/interview/voice/check': { body: { configured: false, upstream_ms: null } } })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: '下一步：检测设备' }))
  expect(await screen.findByText(/语音服务还没有配置/)).toBeInTheDocument()
  expect(button('下一步')).toBeDisabled()
})

test('网络延迟偏高：提示但不拦', async () => {
  mockApi({ ...base, 'GET /api/interview/voice/check': { body: { configured: true, upstream_ms: 900 } } })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: '下一步：检测设备' }))
  expect(await screen.findByText(/服务器到语音服务的网络延迟偏高（900 毫秒）/)).toBeInTheDocument()
})

test('说明里有真实面签节奏、本次规则和录音告知，点开始才接通', async () => {
  mockApi(base)
  const user = userEvent.setup()
  open()
  await toBrief(user)
  expect(screen.getByText(/真实面签的节奏/)).toBeInTheDocument()
  expect(screen.getByText(/本次是仿真/)).toBeInTheDocument()
  expect(screen.getByText(/全程录音/)).toBeInTheDocument()
  expect(sockets.length).toBe(0)
  await user.click(button('开始面试'))
  await waitFor(() => expect(sockets.length).toBe(1))
  expect((sockets[0] as unknown as { url: string }).url).toMatch(/\/api\/interview\/sessions\/i1\/voice$/)
})

test('仿真：显示状态、计时和字幕，没有提示和点评；结束后显示结论和录音', async () => {
  mockApi(base)
  const user = userEvent.setup()
  open()
  const socket = await toLive(user)
  const phase = () => screen.getByTestId('voice-phase').textContent
  expect(phase()).toBe('思考中')
  expect(screen.getByTestId('voice-timer').textContent).toBe('00:00')

  act(() => {
    socket.recv({ type: 'audio_start', rid: 1, speaker: 'interviewer', no_barge: false, text: '你去美国做什么？' })
    socket.audio()
  })
  expect(phase()).toBe('说话中')
  expect(screen.getByText('你去美国做什么？')).toBeInTheDocument()
  act(() => {
    socket.recv({ type: 'audio_end', rid: 1 })
    engine.onPlaybackEnd?.(1)
  })
  expect(phase()).toBe('聆听中')
  act(() => socket.recv({ type: 'partial', text: '去开' }))
  expect(screen.getByText('去开')).toBeInTheDocument()
  await user.click(button('我说完了'))
  expect(socket.json('done')).toEqual([{ type: 'done' }])
  act(() => {
    socket.recv({ type: 'state', value: 'thinking' })
    socket.recv({ type: 'heard', text: '去开会。' })
  })
  expect(phase()).toBe('思考中')
  expect(screen.getByText('去开会。')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '我说完了' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /提示|重答|下一题/ })).not.toBeInTheDocument()
  // 可以关掉字幕
  await user.click(screen.getByRole('switch', { name: '显示文字' }))
  expect(screen.queryByText('去开会。')).not.toBeInTheDocument()
  expect(screen.queryByText('你去美国做什么？')).not.toBeInTheDocument()

  act(() => socket.recv({ type: 'ended', status: 'finished', verdict: 'further_review', recording_file_id: 'f1' }))
  expect(await screen.findByText('模拟结论：需进一步了解')).toBeInTheDocument()
  expect(screen.getByText(/不代表真实签证结果/)).toBeInTheDocument()
  expect(await screen.findByTestId('voice-recording')).toHaveAttribute('src', '/api/files/f1/content')
  expect(screen.getByRole('link', { name: '查看本场评估报告' })).toHaveAttribute(
    'href',
    '/cases/c1/interview/i1/report',
  )
  expect(engine.closed).toBe(true)
})

test('训练：显示面试官的话和点评，保留提示、重答、下一题', async () => {
  const training = aSession({ mode: 'training' })
  mockApi({
    ...base,
    'POST /api/interview/sessions': { body: training },
    'GET /api/interview/sessions/i1': { body: training },
  })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('radio', { name: '训练' }))
  const socket = await toLive(user, { ...READY, mode: 'training' })
  act(() =>
    socket.recv({
      type: 'audio_start',
      rid: 1,
      speaker: 'interviewer',
      no_barge: false,
      text: '你这次去美国做什么？',
      awaiting: 'answer',
    }),
  )
  expect(screen.getByText('你这次去美国做什么？')).toBeInTheDocument()
  await user.click(button(/^提\s*示$/))
  expect(socket.json('command')).toEqual([{ type: 'command', name: 'hint' }])

  act(() => {
    socket.recv({ type: 'heard', text: '去开会。' })
    socket.recv({ type: 'coach', kind: 'feedback', text: '回答太短，说清楚去哪里、开什么会。', awaiting: 'review' })
  })
  expect(screen.getByText('去开会。')).toBeInTheDocument()
  expect(screen.getByText(/回答太短/)).toBeInTheDocument()
  await user.click(button(/^重\s*答$/))
  await user.click(button('下一题'))
  expect(socket.json('command').map((m) => m.name)).toEqual(['hint', 'retry', 'next'])
})

test('结束面试要确认', async () => {
  mockApi(base)
  const user = userEvent.setup()
  open()
  const socket = await toLive(user)
  act(() => socket.recv({ type: 'state', value: 'listening' }))
  await user.click(button('结束面试'))
  expect(socket.json('command')).toEqual([])
  await user.click(await screen.findByRole('button', { name: /^结\s*束$/ }))
  expect(socket.json('command')).toEqual([{ type: 'command', name: 'end' }])
})

test('断线时显示正在重连', async () => {
  mockApi(base)
  const user = userEvent.setup()
  open()
  const socket = await toLive(user)
  act(() => socket.drop())
  expect(screen.getByTestId('voice-phase').textContent).toBe('连接断开，正在重连')
})

test('以前的场次：结束的可以查看结论和录音', async () => {
  const finished = aSession({ status: 'finished', verdict: 'pass' })
  mockApi({
    ...base,
    'GET /api/interview/sessions': { body: { items: [finished], total: 1 } },
    'GET /api/interview/sessions/i1': { body: finished },
  })
  const user = userEvent.setup()
  open()
  await user.click(await screen.findByRole('button', { name: /查\s*看/ }))
  expect(await screen.findByText('模拟结论：通过')).toBeInTheDocument()
  expect(await screen.findByTestId('voice-recording')).toHaveAttribute('src', '/api/files/f1/content')
})
