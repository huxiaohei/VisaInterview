import type { FeatureDef } from '../../app/features'
import InterviewEntry from './InterviewEntry'

/**
 * 模拟面签。挂在个案下面，没有自己的导航项；入口是个案页上的链接。
 * 默认是语音版；地址后面加 ?text=1 是文字版（备用）。
 */
export const feature: FeatureDef = {
  id: 'interview',
  routes: [{ path: 'cases/:caseId/interview', Component: InterviewEntry }],
}
