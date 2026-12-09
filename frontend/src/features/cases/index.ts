import type { FeatureDef } from '../../app/features'
import CaseDetailPage from './CaseDetailPage'
import CaseListPage from './CaseListPage'
import FactSheetPage from './FactSheetPage'

/** 个案、材料、事实底稿的页面。首页就是个案列表（index 路由替换默认首页）。 */
export const feature: FeatureDef = {
  id: 'cases',
  routes: [
    { index: true, Component: CaseListPage },
    { path: 'cases/:caseId', Component: CaseDetailPage },
    { path: 'cases/:caseId/facts', Component: FactSheetPage },
  ],
}
