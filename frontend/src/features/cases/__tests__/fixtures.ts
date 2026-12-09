import type { components } from '../../../api/schema'

type CaseOut = components['schemas']['CaseOut']
type MaterialOut = components['schemas']['MaterialOut']
type FactSheetOut = components['schemas']['FactSheetOut']

export const noNotifications = { body: { items: [], total: 0, unread_count: 0 } }

export function aCase(over: Partial<CaseOut> = {}): CaseOut {
  return {
    id: 'c1',
    applicant_name: '陈明远',
    applicant_department: '海外市场部',
    applicant_position: '市场经理',
    purposes: ['exhibition_or_conference', 'partner_visit'],
    planned_start: '2027-03-08',
    planned_end: '2027-03-14',
    is_first_time: true,
    interview_city: null,
    interview_date: null,
    status: 'collecting',
    status_label: '材料收集中',
    next_step: '核对并确认抽取结果：还有 1 份材料没有确认。',
    material_count: 1,
    unconfirmed_count: 1,
    has_fact_sheet: false,
    created_at: '2026-12-07T08:00:00Z',
    ...over,
  }
}

export function aMaterial(over: Partial<MaterialOut> = {}): MaterialOut {
  return {
    id: 'm1',
    case_id: 'c1',
    type: 'passport',
    type_label: '护照信息页',
    category: '身份',
    file: { id: 'f1', filename: '护照.pdf', content_type: 'application/pdf', size: 1000 },
    version: 1,
    version_count: 1,
    supersedes_id: null,
    is_current: true,
    status: 'ready',
    error: null,
    type_source: 'model',
    type_confidence: 'high',
    summary: '陈明远的护照信息页',
    text: '护照 PASSPORT',
    fields: [
      {
        key: 'name_zh',
        label: '中文姓名',
        value: '陈明远',
        model_value: '陈明远',
        confidence: 'high',
        evidence: '',
        confirmed: false,
      },
      {
        key: 'passport_no',
        label: '护照号',
        value: 'EK7203561',
        model_value: 'EK7203561',
        confidence: 'low',
        evidence: 'EK7203561',
        confirmed: false,
      },
    ],
    low_confidence_count: 1,
    unconfirmed_field_count: 2,
    confirmed_at: null,
    created_at: '2026-12-07T08:01:00Z',
    ...over,
  }
}

export const materialTypes = [
  { key: 'passport', label: '护照信息页', category: '身份' },
  { key: 'id_card', label: '身份证', category: '身份' },
  { key: 'itinerary', label: '行程安排', category: '出行目的' },
  { key: 'other', label: '其他', category: '其他' },
]

const source = (id: string, label: string, filename: string, value: string) => ({
  material_id: id,
  material_type: 'x',
  material_label: label,
  material_version: 1,
  filename,
  field_key: 'stay_days',
  field_label: '停留天数',
  value,
  evidence: '',
})

export function aSheet(over: Partial<FactSheetOut> = {}): FactSheetOut {
  return {
    id: 's1',
    case_id: 'c1',
    version: 2,
    basis: 'materials',
    created_at: '2026-12-07T09:00:00Z',
    confirmed_at: '2026-12-07T09:00:00Z',
    conflict_count: 1,
    wording_diff_count: 1,
    materials: [],
    facts: [
      {
        key: 'name_zh',
        label: '中文姓名',
        group: '身份',
        conflict: false,
        kind: 'exact',
        values: [{ value: '陈明远', sources: [source('m1', '护照信息页', '护照.pdf', '陈明远')] }],
      },
      {
        key: 'stay_days',
        label: '停留天数',
        group: '出行',
        conflict: true,
        kind: 'exact',
        values: [
          { value: '7', sources: [source('m2', '邀请函', '邀请函.pdf', '7')] },
          { value: '12', sources: [source('m3', '行程安排', '行程单.pdf', '12')] },
        ],
      },
      {
        key: 'expense_bearer',
        label: '费用承担方',
        group: '出行',
        conflict: true,
        kind: 'descriptive',
        values: [
          { value: '我公司', sources: [source('m4', '在职证明', '在职证明.pdf', '我公司')] },
          { value: 'his employer', sources: [source('m5', '名片', '名片.jpg', 'his employer')] },
        ],
      },
    ],
    ...over,
  }
}
