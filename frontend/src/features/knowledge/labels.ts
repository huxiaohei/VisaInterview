import type { components } from '../../api/schema'

export type CompanyEntryType = components['schemas']['CompanyEntryType']
export type PolicyCategory = components['schemas']['PolicyCategory']

/** 顺序与后端 app/knowledge/constants.py 一致，也是页面上的显示顺序。 */
export const COMPANY_TYPE_LABELS: Record<CompanyEntryType, string> = {
  company_intro: '公司介绍',
  business_statement: '业务口径',
  position_duties: '岗位职责口径',
  entities: '主体与关联方',
  faq: '常见问题',
}

export const POLICY_CATEGORY_LABELS: Record<PolicyCategory, string> = {
  process: '申请流程',
  materials: '材料要求',
  interview_rules: '面谈规则',
  b1_activities: 'B-1 允许与不允许的活动',
  fees_timing: '费用与时效',
  policy_changes: '政策变动记录',
}

export function options<T extends string>(labels: Record<T, string>) {
  return (Object.keys(labels) as T[]).map((value) => ({ value, label: labels[value] }))
}

/** 来源链接：必须是带域名的 http/https 网址（后端还会再校验一次）。 */
export function isValidSourceUrl(value: string): boolean {
  const text = value.trim()
  if (/\s/.test(text)) return false
  try {
    const url = new URL(text)
    return (url.protocol === 'http:' || url.protocol === 'https:') && url.hostname.includes('.')
  } catch {
    return false
  }
}

/** 核实日期按浏览器所在时区显示成 2026-12-07。 */
export function formatDate(iso: string): string {
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}
