import type { FeatureDef } from '../../app/features'
import EvaluationPage from './EvaluationPage'

/**
 * 面签评估报告。挂在个案下面，没有自己的导航项。
 * - cases/:caseId/interview/:sessionId/report  某一场仿真面试的评估报告（面试结束页跳到这里）
 * - cases/:caseId/evaluation                    该个案最近一场正常结束的仿真面试的评估报告（个案页的入口）
 */
export const feature: FeatureDef = {
  id: 'evaluation',
  routes: [
    { path: 'cases/:caseId/interview/:sessionId/report', Component: EvaluationPage },
    { path: 'cases/:caseId/evaluation', Component: EvaluationPage },
  ],
}
