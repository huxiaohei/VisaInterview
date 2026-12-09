import type { FeatureDef } from '../../app/features'
import ExamplePage from './ExamplePage'

/**
 * 功能模块的接入点：导出一个名为 feature 的 FeatureDef，外壳会自动把路由和导航汇总进去。
 * 不需要改 src/app/ 里的任何文件。
 */
export const feature: FeatureDef = {
  id: 'example',
  routes: [{ path: 'example', Component: ExamplePage }],
  nav: [{ label: '示范', path: '/example', order: 800 }],
}
