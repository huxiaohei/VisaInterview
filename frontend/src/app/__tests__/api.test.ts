import { expect, test } from 'vitest'
import { ApiError, api } from '../../api/client'
import { mockApi } from '../../test/mockApi'

test('api 把错误体转成 ApiError，204 返回 undefined，json 选项会序列化', async () => {
  const { calls } = mockApi({
    'POST /api/x': { status: 409, body: { code: 'conflict', message: '已经存在' } },
    'POST /api/y': { status: 204 },
  })
  const err = await api('/api/x', { method: 'POST', json: { a: 1 } }).catch((e) => e)
  expect(err).toBeInstanceOf(ApiError)
  expect(err).toMatchObject({ status: 409, code: 'conflict', message: '已经存在' })
  expect(calls[0].body).toEqual({ a: 1 })
  expect(await api('/api/y', { method: 'POST' })).toBeUndefined()
})
