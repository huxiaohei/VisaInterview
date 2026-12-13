import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import { expect, test } from 'vitest'
import { mockApi } from '../../../test/mockApi'
import { renderApp, renderPage } from '../../../test/render'
import CaseDetailPage from '../CaseDetailPage'
import CaseListPage from '../CaseListPage'
import FactSheetPage from '../FactSheetPage'
import { feature } from '../index'
import { aCase, aMaterial, aSheet, materialTypes, noNotifications } from './fixtures'

const detail = (
  <Routes>
    <Route path="/cases/:caseId" element={<CaseDetailPage />} />
  </Routes>
)
const sheetPage = (
  <Routes>
    <Route path="/cases/:caseId/facts" element={<FactSheetPage />} />
  </Routes>
)

function detailApi(extra: Parameters<typeof mockApi>[0] = {}) {
  return mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': { body: aCase() },
    'GET /api/materials/types': { body: materialTypes },
    'GET /api/materials': {
      body: {
        items: [aMaterial()],
        total: 1,
        checklist: [
          { label: '护照信息页', satisfied: true },
          { label: '在职证明', satisfied: false },
        ],
      },
    },
    'GET /api/facts': { body: { sheet: null, stale: false } },
    ...extra,
  })
}

test('首页就是个案列表', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases': { body: { items: [aCase()], total: 1 } },
  })
  renderApp({ features: [feature], route: '/' })
  expect(await screen.findByText('陈明远')).toBeInTheDocument()
  expect(screen.getByText('材料收集中')).toBeInTheDocument()
  expect(screen.getByText('参展或参会、拜访合作方')).toBeInTheDocument()
  expect(screen.getByText(/还有 1 份材料没有确认/)).toBeInTheDocument()
})

test('删除个案：确认后调用删除接口并刷新列表', async () => {
  let deleted = false
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases': () => ({
      body: deleted ? { items: [], total: 0 } : { items: [aCase()], total: 1 },
    }),
    'DELETE /api/cases/c1': () => {
      deleted = true
      return { status: 204 }
    },
  })
  renderApp({ features: [feature], route: '/' })
  await screen.findByText('陈明远')
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: /删除/ }))
  expect(await screen.findByText(/不能恢复/)).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '确定删除' }))
  await waitFor(() => expect(screen.queryByText('陈明远')).not.toBeInTheDocument())
  expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/cases/c1')).toBe(true)
})

test('删除个案被拒绝时显示后端的中文信息', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases': { body: { items: [aCase()], total: 1 } },
    'DELETE /api/cases/c1': {
      status: 409,
      body: { code: 'conflict', message: '这个个案还有任务正在处理中，请等处理完再删除' },
    },
  })
  renderApp({ features: [feature], route: '/' })
  await screen.findByText('陈明远')
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: /删除/ }))
  await user.click(await screen.findByRole('button', { name: '确定删除' }))
  expect(await screen.findByText(/任务正在处理中/)).toBeInTheDocument()
  expect(screen.getByText('陈明远')).toBeInTheDocument()
})

test('新建个案：填表后提交，然后进入个案页', async () => {
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases': { body: { items: [], total: 0 } },
    'POST /api/cases': { status: 201, body: aCase({ id: 'c9' }) },
  })
  const user = userEvent.setup()
  const { router } = renderPage(<CaseListPage />)
  await user.click(await screen.findByRole('button', { name: /新建个案/ }))
  const dialog = await screen.findByRole('dialog', {}, { timeout: 5000 })
  await user.type(within(dialog).getByLabelText('申请人姓名'), '陈明远')
  await user.type(within(dialog).getByLabelText('部门'), '海外市场部')
  await user.type(within(dialog).getByLabelText('岗位'), '市场经理')
  await user.click(within(dialog).getByLabelText('参展或参会'))
  await user.click(within(dialog).getByLabelText('培训'))
  await user.type(within(dialog).getByLabelText('计划出发日期'), '2027-03-08')
  await user.type(within(dialog).getByLabelText('计划返回日期'), '2027-03-14')
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))

  await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true))
  expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
    applicant_name: '陈明远',
    applicant_department: '海外市场部',
    applicant_position: '市场经理',
    purposes: ['exhibition_or_conference', 'training'],
    planned_start: '2027-03-08',
    planned_end: '2027-03-14',
    is_first_time: true,
    interview_city: null,
    interview_date: null,
  })
  await waitFor(() => expect(router.state.location.pathname).toBe('/cases/c9'))
})

test('新建个案：没填必填项时不提交', async () => {
  const { calls } = mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases': { body: { items: [], total: 0 } },
  })
  const user = userEvent.setup()
  renderPage(<CaseListPage />)
  await user.click(await screen.findByRole('button', { name: /新建个案/ }))
  const dialog = await screen.findByRole('dialog', {}, { timeout: 5000 })
  await user.click(within(dialog).getByRole('button', { name: /保\s*存/ }))
  // 表单校验是异步的，机器忙时会慢，多等一会儿
  expect(
    await within(dialog).findByText('请填写申请人姓名', {}, { timeout: 5000 }),
  ).toBeInTheDocument()
  // 两条提示不是同一时刻渲染出来的，第二条也要等
  expect(await within(dialog).findByText('请至少选择一项出行目的')).toBeInTheDocument()
  expect(calls.some((c) => c.method === 'POST')).toBe(false)
})

test('个案页显示状态、下一步、材料清单提示和材料', async () => {
  detailApi()
  renderPage(detail, { route: '/cases/c1' })
  expect(await screen.findByText('材料收集中')).toBeInTheDocument()
  expect(screen.getByText(/还有 1 份材料没有确认/)).toBeInTheDocument()
  expect(await screen.findByText('护照.pdf')).toBeInTheDocument()
  expect(screen.getByText(/1 项需重点核对/)).toBeInTheDocument()
  expect(screen.getByText(/还缺：在职证明/)).toBeInTheDocument()
})

test('核对抽取结果：把握不大的字段高亮，改值后全部确认', async () => {
  const { calls } = detailApi({
    'POST /api/materials/m1/confirm': { body: aMaterial({ confirmed_at: '2026-12-07T08:05:00Z' }) },
  })
  const user = userEvent.setup()
  renderPage(detail, { route: '/cases/c1' })
  await user.click(await screen.findByRole('button', { name: '核对' }))
  const drawer = await screen.findByRole('dialog', {}, { timeout: 5000 })
  const passport = within(drawer).getByLabelText('护照号')
  expect(passport).toHaveValue('EK7203561')
  expect(within(drawer).getByText('把握不大，请重点核对')).toBeInTheDocument()
  await user.clear(passport)
  await user.type(passport, 'EK7203567')
  await user.click(within(drawer).getByRole('button', { name: '全部确认' }))
  await waitFor(() =>
    expect(calls.find((c) => c.path === '/api/materials/m1/confirm')?.body).toEqual({
      fields: [
        { key: 'name_zh', value: '陈明远', confirmed: false },
        { key: 'passport_no', value: 'EK7203567', confirmed: false },
      ],
    }),
  )
})

test('上传文件：先传文件再建材料', async () => {
  const { calls } = detailApi({
    'POST /api/files': {
      status: 201,
      body: { id: 'f2', filename: '行程.pdf', content_type: 'application/pdf', size: 9 },
    },
    'POST /api/materials': { status: 201, body: aMaterial({ id: 'm2', status: 'processing' }) },
  })
  renderPage(detail, { route: '/cases/c1' })
  await screen.findByText('护照.pdf')
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!
  await userEvent.setup().upload(input, new File(['%PDF-1.4'], '行程.pdf', { type: 'application/pdf' }))
  await waitFor(() =>
    expect(calls.find((c) => c.method === 'POST' && c.path === '/api/materials')?.body).toEqual({
      case_id: 'c1',
      file_id: 'f2',
    }),
  )
  const form = calls.find((c) => c.path === '/api/files')?.body as FormData
  expect(form.get('case_id')).toBe('c1')
})

test('生成事实底稿被拒绝时显示后端的中文信息', async () => {
  detailApi({
    'POST /api/facts': {
      status: 409,
      body: { code: 'conflict', message: '还有 1 份材料没有确认：《护照.pdf》。请先逐份确认' },
    },
  })
  const user = userEvent.setup()
  renderPage(detail, { route: '/cases/c1' })
  await user.click(await screen.findByRole('button', { name: '生成事实底稿' }))
  expect(await screen.findByText(/请先逐份确认/)).toBeInTheDocument()
})

test('有事实底稿后，个案页出现进入材料预检的链接', async () => {
  detailApi({ 'GET /api/facts': { body: { sheet: aSheet(), stale: false } } })
  renderPage(detail, { route: '/cases/c1' })
  const link = await screen.findByRole('link', { name: '材料预检' })
  expect(link).toHaveAttribute('href', '/cases/c1/precheck')
})

test('有事实底稿后，个案页出现进入模拟面签的链接', async () => {
  detailApi({ 'GET /api/facts': { body: { sheet: aSheet(), stale: false } } })
  renderPage(detail, { route: '/cases/c1' })
  const link = await screen.findByRole('link', { name: '模拟面签' })
  expect(link).toHaveAttribute('href', '/cases/c1/interview')
})

test('有事实底稿后，个案页出现进入评估报告的链接；没有时不出现', async () => {
  detailApi({ 'GET /api/facts': { body: { sheet: aSheet(), stale: false } } })
  const view = renderPage(detail, { route: '/cases/c1' })
  const link = await screen.findByRole('link', { name: '评估报告' })
  expect(link).toHaveAttribute('href', '/cases/c1/evaluation')
  view.unmount()

  detailApi()
  renderPage(detail, { route: '/cases/c1' })
  expect(await screen.findByText('生成事实底稿')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '评估报告' })).not.toBeInTheDocument()
})

test('没有事实底稿时，个案页不出现材料预检的链接', async () => {
  detailApi()
  renderPage(detail, { route: '/cases/c1' })
  expect(await screen.findByText('生成事实底稿')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '材料预检' })).not.toBeInTheDocument()
})

test('有事实底稿后，个案页出现进入 DS-160 核对的链接；没有时不出现', async () => {
  detailApi({ 'GET /api/facts': { body: { sheet: aSheet(), stale: false } } })
  const view = renderPage(detail, { route: '/cases/c1' })
  const link = await screen.findByRole('link', { name: 'DS-160 核对' })
  expect(link).toHaveAttribute('href', '/cases/c1/ds160')
  view.unmount()

  detailApi()
  renderPage(detail, { route: '/cases/c1' })
  expect(await screen.findByText('生成事实底稿')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'DS-160 核对' })).not.toBeInTheDocument()
})

test('事实底稿页：取值不同的事实两个值都列出并带来源', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': { body: aCase({ has_fact_sheet: true }) },
    'GET /api/facts': { body: { sheet: aSheet(), stale: true } },
  })
  renderPage(sheetPage, { route: '/cases/c1/facts' })
  expect(await screen.findByText('停留天数')).toBeInTheDocument()
  expect(screen.getByText(/1 条事实在不同材料里取值不同/)).toBeInTheDocument()
  expect(screen.getByText('取值不同')).toBeInTheDocument()
  // 描述性的内容措辞不同，单独标成"表述不同"
  expect(screen.getByText('表述不同')).toBeInTheDocument()
  expect(screen.getByText(/另有 1 条描述性的内容/)).toBeInTheDocument()
  expect(screen.getByText(/邀请函《邀请函.pdf》/)).toBeInTheDocument()
  expect(screen.getByText(/行程安排《行程单.pdf》/)).toBeInTheDocument()
  expect(screen.getByText(/材料有变动/)).toBeInTheDocument()
})

test('还没有事实底稿时给出提示', async () => {
  mockApi({
    'GET /api/notifications': noNotifications,
    'GET /api/cases/c1': { body: aCase() },
    'GET /api/facts': { body: { sheet: null, stale: false } },
  })
  renderPage(sheetPage, { route: '/cases/c1/facts' })
  expect(await screen.findByText(/还没有生成事实底稿/)).toBeInTheDocument()
})
