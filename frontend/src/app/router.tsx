import { Result } from 'antd'
import { createBrowserRouter } from 'react-router-dom'
import type { RouteObject } from 'react-router-dom'
import { features } from './features'
import type { FeatureDef } from './features'
import HomePage from './home/HomePage'
import AppLayout from './layout/AppLayout'

/** 外壳自带的页面，写法和功能模块一样。 */
const coreFeature: FeatureDef = {
  id: 'core',
  routes: [{ index: true, element: <HomePage /> }],
  nav: [{ label: '首页', path: '/', order: -100 }],
}

export function buildRoutes(fs: FeatureDef[]): RouteObject[] {
  const all = [coreFeature, ...fs]
  const homes = fs.filter((f) => f.routes.some((r) => r.index))
  if (homes.length > 1) {
    throw new Error(`只能有一个功能模块声明首页（index 路由），现在有：${homes.map((f) => f.id).join('、')}`)
  }
  // 功能模块声明了 index 路由时，用它替换默认首页
  const coreRoutes = coreFeature.routes.filter((r) => !(r.index && homes.length === 1))
  return [
    {
      path: '/',
      element: <AppLayout features={all} />,
      children: [
        ...coreRoutes,
        ...fs.flatMap((f) => f.routes),
        { path: '*', element: <Result status="404" title="页面不存在" /> },
      ],
    },
  ]
}

export function createAppRouter() {
  return createBrowserRouter(buildRoutes(features))
}
