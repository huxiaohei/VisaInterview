import type { RouteObject } from 'react-router-dom'

/**
 * 功能模块的接入点。每个模块在 src/features/<模块>/index.ts 里：
 *
 *   export const feature: FeatureDef = { id: 'example', routes: [...], nav: [...] }
 *
 * 这里自动汇总，不需要改任何共用文件。
 */

export interface NavItem {
  label: string
  path: string
  /** 越小越靠前；不写的排在最后。 */
  order?: number
}

export interface FeatureDef {
  id: string
  /** 挂在带导航的页面布局之内。path 写 'example' 或 '/example' 都可以。写 index: true 会替换默认首页。 */
  routes: RouteObject[]
  nav?: NavItem[]
}

export function collectFeatures(mods: Record<string, { feature: FeatureDef }>): FeatureDef[] {
  const seen = new Map<string, string>()
  const result: FeatureDef[] = []
  for (const file of Object.keys(mods).sort()) {
    const feature = mods[file]?.feature
    if (!feature?.id || !Array.isArray(feature.routes)) {
      throw new Error(`${file} 没有导出合法的 feature（需要 id 和 routes）`)
    }
    const other = seen.get(feature.id)
    if (other) throw new Error(`功能模块 id 重复：${feature.id}（${other} 和 ${file}）`)
    seen.set(feature.id, file)
    result.push(feature)
  }
  return result
}

export function navItems(fs: FeatureDef[]): NavItem[] {
  return fs
    .flatMap((f) => f.nav ?? [])
    .map((item, index) => ({ item, index }))
    .sort(
      (a, b) =>
        (a.item.order ?? Number.POSITIVE_INFINITY) - (b.item.order ?? Number.POSITIVE_INFINITY) ||
        a.index - b.index,
    )
    .map(({ item }) => item)
}

export const features: FeatureDef[] = collectFeatures(
  import.meta.glob<{ feature: FeatureDef }>('../features/*/index.ts', { eager: true }),
)
