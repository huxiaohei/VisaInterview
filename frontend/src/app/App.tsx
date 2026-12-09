// antd 5 配 React 19 需要的官方兼容补丁，必须最先导入
import '@ant-design/v5-patch-for-react-19'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { useState } from 'react'
import { RouterProvider } from 'react-router-dom'
import { ApiError } from '../api/client'
import { createAppRouter } from './router'

type Router = ReturnType<typeof createAppRouter>

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // 只对网络错误和 5xx 重试一次；4xx 是确定的结果，不重试
        retry: (count, error) =>
          count < 1 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
        refetchOnWindowFocus: false,
      },
    },
  })
}

/** router 只在测试里传。 */
export default function App(props: { router?: Router }) {
  const [queryClient] = useState(createQueryClient)
  const [router] = useState(() => props.router ?? createAppRouter())
  return (
    <ConfigProvider locale={zhCN}>
      <AntApp style={{ height: '100%' }}>
        <QueryClientProvider client={queryClient}>
          <RouterProvider router={router} />
        </QueryClientProvider>
      </AntApp>
    </ConfigProvider>
  )
}
