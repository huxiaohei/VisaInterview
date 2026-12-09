import { vi } from 'vitest'

export interface MockResponse {
  status?: number
  body?: unknown
}
export interface MockCall {
  method: string
  path: string
  query: URLSearchParams
  body: unknown
}
type Handler = (call: MockCall) => MockResponse | Promise<MockResponse>

/**
 * 替换全局 fetch。键是 "方法 路径"（不含查询串），值是固定响应或函数。
 * 没登记的请求返回 404。返回的 calls 记录了所有请求，供断言。
 *
 *   const { calls } = mockApi({ 'GET /api/example/runs/1': { body: { status: 'done' } } })
 */
export function mockApi(handlers: Record<string, MockResponse | Handler>) {
  const calls: MockCall[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === 'string' ? input : input.toString(), 'http://localhost')
    const method = (init?.method ?? 'GET').toUpperCase()
    let body: unknown = init?.body
    if (typeof body === 'string') {
      try {
        body = JSON.parse(body)
      } catch {
        // 保留原字符串
      }
    }
    const call = { method, path: url.pathname, query: url.searchParams, body }
    calls.push(call)
    const handler = handlers[`${method} ${url.pathname}`]
    const res: MockResponse =
      handler === undefined
        ? { status: 404, body: { code: 'not_found', message: '接口不存在' } }
        : typeof handler === 'function'
          ? await handler(call)
          : handler
    const status = res.status ?? 200
    return new Response(status === 204 ? null : JSON.stringify(res.body ?? {}), {
      status,
      headers: { 'Content-Type': 'application/json' },
    })
  })
  vi.stubGlobal('fetch', fetchMock)
  return { calls, fetchMock }
}
