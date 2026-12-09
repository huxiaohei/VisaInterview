import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import { navItems } from '../../../app/features'
import { mockApi } from '../../../test/mockApi'
import { renderApp, renderPage } from '../../../test/render'
import ExamplePage from '../ExamplePage'
import { feature } from '../index'

const pdf = () => new File(['%PDF-1.4 test'], '护照.pdf', { type: 'application/pdf' })
const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }

async function chooseFile() {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!
  await userEvent.setup().upload(input, pdf())
}

test('导航里有"示范"', () => {
  expect(navItems([feature]).map((n) => n.label)).toEqual(['示范'])
})

test('上传文件后轮询到完成并显示摘要', async () => {
  let polls = 0
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'POST /api/files': {
      status: 201,
      body: { id: 'f1', filename: '护照.pdf', content_type: 'application/pdf', size: 13 },
    },
    'POST /api/example/runs': { status: 201, body: { id: 'r1', status: 'pending' } },
    'GET /api/example/runs/r1': () => {
      polls += 1
      return polls < 2
        ? { body: { id: 'r1', status: 'pending', summary: null } }
        : { body: { id: 'r1', status: 'done', summary: '这是一份护照信息页' } }
    },
  })
  // 渲染整个外壳加本模块：验证路由接入，以及完成后铃铛会刷新
  renderApp({ features: [feature], route: '/example' })
  await screen.findByText('选择文件')
  await chooseFile()

  expect(await screen.findByText(/正在生成摘要/)).toBeInTheDocument()
  expect(await screen.findByText('这是一份护照信息页', {}, { timeout: 6000 })).toBeInTheDocument()
  expect(calls.find((c) => c.path === '/api/files')?.body).toBeInstanceOf(FormData)
  expect(calls.find((c) => c.path === '/api/example/runs')?.body).toEqual({ file_id: 'f1' })
  // 完成后不再轮询，并让通知铃铛刷新
  const pollsWhenDone = polls
  await waitFor(() =>
    expect(calls.filter((c) => c.path === '/api/notifications').length).toBeGreaterThan(1),
  )
  expect(polls).toBe(pollsWhenDone)
})

test('任务失败时显示失败提示', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'POST /api/files': {
      status: 201,
      body: { id: 'f1', filename: '护照.pdf', content_type: 'application/pdf', size: 13 },
    },
    'POST /api/example/runs': { status: 201, body: { id: 'r1', status: 'pending' } },
    'GET /api/example/runs/r1': { body: { id: 'r1', status: 'failed', summary: null } },
  })
  renderPage(<ExamplePage />)
  await chooseFile()
  expect(await screen.findByText(/摘要生成失败/)).toBeInTheDocument()
})

test('上传被后端拒绝时显示后端返回的中文信息', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'POST /api/files': {
      status: 413,
      body: { code: 'file_too_large', message: '文件大小超过 20MB 限制' },
    },
  })
  renderPage(<ExamplePage />)
  await chooseFile()
  expect(await screen.findByText('文件大小超过 20MB 限制')).toBeInTheDocument()
})
