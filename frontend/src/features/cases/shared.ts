import type { components } from '../../api/schema'

export type CaseOut = components['schemas']['CaseOut']
export type CaseCreate = components['schemas']['CaseCreate']
export type CasePage = components['schemas']['Page_CaseOut_']
export type TripPurpose = components['schemas']['TripPurpose']
export type MaterialOut = components['schemas']['MaterialOut']
export type MaterialPage = components['schemas']['MaterialPage']
export type MaterialField = components['schemas']['MaterialFieldOut']
export type MaterialTypeOut = components['schemas']['MaterialTypeOut']
export type MaterialVersions = components['schemas']['Page_MaterialOut_']
export type FileOut = components['schemas']['FileOut']
export type FactSheetStatus = components['schemas']['FactSheetStatus']
export type FactSheetOut = components['schemas']['FactSheetOut']
export type Fact = components['schemas']['Fact']

export const PURPOSES: { value: TripPurpose; label: string }[] = [
  { value: 'exhibition_or_conference', label: '参展或参会' },
  { value: 'partner_visit', label: '拜访合作方' },
  { value: 'affiliate_meeting', label: '赴美国关联公司开会' },
  { value: 'training', label: '培训' },
  { value: 'other', label: '其他' },
]

export function purposeText(purposes: TripPurpose[]): string {
  return purposes.map((p) => PURPOSES.find((x) => x.value === p)?.label ?? p).join('、')
}

export function dateRange(start?: string | null, end?: string | null): string {
  if (!start && !end) return '未填'
  return `${start ?? '?'} 至 ${end ?? '?'}`
}

export function dateTime(iso: string): string {
  return new Date(iso).toLocaleString('zh-CN', { hour12: false })
}

export const fileUrl = (fileId: string) => `/api/files/${fileId}/content`

/** 查询键。改了数据后让对应的键失效。 */
export const keys = {
  cases: ['cases'] as const,
  case: (id: string) => ['cases', id] as const,
  materials: (caseId: string) => ['materials', caseId] as const,
  versions: (materialId: string) => ['materials', 'versions', materialId] as const,
  types: ['materials', 'types'] as const,
  facts: (caseId: string) => ['facts', caseId] as const,
}

export const UPLOAD_ACCEPT =
  '.pdf,.jpg,.jpeg,.png,.heic,.heif,.webp,.gif,.bmp,.tif,.tiff,.doc,.docx,.xls,.xlsx,.txt,.rtf'
