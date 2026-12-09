/**
 * 调后端接口的唯一入口。
 *
 *   const run = await api<Run>('/api/example/runs', { method: 'POST', json: { ... } })
 *   await api('/api/files', { method: 'POST', body: formData })
 *
 * 非 2xx 抛 ApiError（message 是后端返回的中文信息，可直接显示）。
 * 类型从 ./schema（make api-types 生成）取。
 */

export class ApiError extends Error {
  status: number
  code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

export type ApiInit = RequestInit & { json?: unknown }

export async function api<T = void>(path: string, init: ApiInit = {}): Promise<T> {
  const { json, headers, ...rest } = init
  const request: RequestInit = { credentials: 'same-origin', ...rest }
  if (json !== undefined) {
    request.body = JSON.stringify(json)
    request.headers = { 'Content-Type': 'application/json', ...headers }
  } else if (headers) {
    request.headers = headers
  }

  let response: Response
  try {
    response = await fetch(path, request)
  } catch {
    throw new ApiError(0, 'network_error', '网络连接失败，请稍后重试')
  }

  if (response.ok) {
    if (response.status === 204) return undefined as T
    return (await response.json()) as T
  }

  let code = `http_${response.status}`
  let message = '请求失败，请稍后重试'
  try {
    const body = await response.json()
    if (typeof body?.code === 'string') code = body.code
    if (typeof body?.message === 'string') message = body.message
  } catch {
    // 响应体不是 JSON，用默认信息
  }
  throw new ApiError(response.status, code, message)
}

/** 把任意异常变成可显示的中文信息。 */
export function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : '出错了，请稍后重试'
}
