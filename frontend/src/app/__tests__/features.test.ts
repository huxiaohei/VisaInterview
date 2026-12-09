import { expect, test } from 'vitest'
import { collectFeatures, navItems } from '../features'

test('collectFeatures 汇总各模块，navItems 按 order 排序', () => {
  const fs = collectFeatures({
    '../features/a/index.ts': {
      feature: { id: 'a', routes: [], nav: [{ label: '甲', path: '/a', order: 2 }] },
    },
    '../features/b/index.ts': {
      feature: { id: 'b', routes: [], nav: [{ label: '乙', path: '/b', order: 1 }] },
    },
  })
  expect(navItems(fs).map((n) => n.label)).toEqual(['乙', '甲'])
})

test('collectFeatures 遇到重复 id 报错', () => {
  expect(() =>
    collectFeatures({
      '../features/a/index.ts': { feature: { id: 'same', routes: [] } },
      '../features/b/index.ts': { feature: { id: 'same', routes: [] } },
    }),
  ).toThrow(/same/)
})

test('collectFeatures 遇到没有导出 feature 的模块时报错并指出文件', () => {
  expect(() =>
    collectFeatures({ '../features/broken/index.ts': {} as never }),
  ).toThrow(/broken/)
})

test('没写 order 的导航项排在写了的后面，同序按声明顺序', () => {
  const fs = collectFeatures({
    '../features/a/index.ts': {
      feature: {
        id: 'a',
        routes: [],
        nav: [
          { label: '无序一', path: '/1' },
          { label: '有序', path: '/2', order: 5 },
          { label: '无序二', path: '/3' },
        ],
      },
    },
  })
  expect(navItems(fs).map((n) => n.label)).toEqual(['有序', '无序一', '无序二'])
})
