import type { FeatureDef } from '../../app/features'
import PrecheckPage from './PrecheckPage'

/** 材料预检。挂在个案下面，没有自己的导航项；入口是个案页上的链接。 */
export const feature: FeatureDef = {
  id: 'precheck',
  routes: [{ path: 'cases/:caseId/precheck', Component: PrecheckPage }],
}
