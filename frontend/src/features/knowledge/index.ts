import type { FeatureDef } from '../../app/features'
import KnowledgePage from './KnowledgePage'

export const feature: FeatureDef = {
  id: 'knowledge',
  routes: [{ path: 'knowledge', Component: KnowledgePage }],
  nav: [{ label: '资料库', path: '/knowledge', order: 600 }],
}
