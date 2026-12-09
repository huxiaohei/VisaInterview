import { render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { createMemoryRouter } from 'react-router-dom'
import App from '../app/App'
import type { FeatureDef } from '../app/features'
import { buildRoutes } from '../app/router'

/** 渲染整个应用外壳（布局、导航、通知）加上给定的功能模块。 */
export function renderApp(opts: { route?: string; features?: FeatureDef[] } = {}) {
  const router = createMemoryRouter(buildRoutes(opts.features ?? []), {
    initialEntries: [opts.route ?? '/'],
  })
  return { router, ...render(<App router={router} />) }
}

/** 只渲染一个页面组件，外面包好路由、数据请求等上下文。功能模块的页面测试用这个。 */
export function renderPage(ui: ReactElement, opts: { route?: string } = {}) {
  const router = createMemoryRouter([{ path: '*', element: ui }], {
    initialEntries: [opts.route ?? '/'],
  })
  return { router, ...render(<App router={router} />) }
}
