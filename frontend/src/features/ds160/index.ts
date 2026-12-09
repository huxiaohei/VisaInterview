import type { FeatureDef } from '../../app/features'
import Ds160Page from './Ds160Page'

/** DS-160 核对。挂在个案下面，没有自己的导航项；入口是个案页上的链接。 */
export const feature: FeatureDef = {
  id: 'ds160',
  routes: [{ path: 'cases/:caseId/ds160', Component: Ds160Page }],
}
