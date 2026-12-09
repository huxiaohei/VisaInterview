import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Descriptions, Result, Space, Spin, Tag, Typography } from 'antd'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import CaseFormModal from './CaseFormModal'
import MaterialsSection from './MaterialsSection'
import { dateRange, dateTime, keys, purposeText } from './shared'
import type { CaseOut, FactSheetOut, FactSheetStatus } from './shared'

/** 个案页：基本信息、当前状态和下一步、材料、事实底稿。 */
export default function CaseDetailPage() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)

  const found = useQuery({
    queryKey: keys.case(caseId),
    queryFn: () => api<CaseOut>(`/api/cases/${caseId}`),
  })
  const facts = useQuery({
    queryKey: keys.facts(caseId),
    queryFn: () => api<FactSheetStatus>(`/api/facts?case_id=${caseId}`),
  })
  const generate = useMutation({
    mutationFn: () => api<FactSheetOut>('/api/facts', { method: 'POST', json: { case_id: caseId } }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: keys.facts(caseId) })
      void queryClient.invalidateQueries({ queryKey: keys.case(caseId) })
    },
  })

  if (found.isLoading) return <Spin />
  if (found.error || !found.data) {
    return <Result status="warning" title={errorMessage(found.error)} extra={<Link to="/">返回个案列表</Link>} />
  }
  const c = found.data
  const sheet = facts.data?.sheet

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card
        title={
          <Space>
            <Link to="/">个案</Link>
            <span>/</span>
            <span>{c.applicant_name}</span>
            <Tag color="blue">{c.status_label}</Tag>
          </Space>
        }
        extra={<Button onClick={() => setEditing(true)}>修改信息</Button>}
      >
        <Alert
          type="info"
          showIcon
          message="下一步"
          description={c.next_step}
          style={{ marginBottom: 16 }}
        />
        <Descriptions column={3} size="small">
          <Descriptions.Item label="部门">{c.applicant_department || '—'}</Descriptions.Item>
          <Descriptions.Item label="岗位">{c.applicant_position || '—'}</Descriptions.Item>
          <Descriptions.Item label="首签">{c.is_first_time ? '是' : '否'}</Descriptions.Item>
          <Descriptions.Item label="出行目的">{purposeText(c.purposes)}</Descriptions.Item>
          <Descriptions.Item label="计划出行">
            {dateRange(c.planned_start, c.planned_end)}
          </Descriptions.Item>
          <Descriptions.Item label="面签">
            {[c.interview_city, c.interview_date].filter(Boolean).join(' ') || '待定（可后补）'}
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <MaterialsSection caseId={caseId} />

      <Card title="事实底稿">
        <Space direction="vertical" style={{ width: '100%' }}>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            把已确认的材料信息汇总成一份，记下每条事实出自哪份材料；不同材料说法不一样的会全部列出。
            后面的预检、DS-160 核对和模拟面签都以它为准。材料全部确认后才能生成。
          </Typography.Paragraph>
          {sheet && (
            <Alert
              type={facts.data?.stale ? 'warning' : sheet.conflict_count > 0 ? 'warning' : 'success'}
              showIcon
              message={
                `第 ${sheet.version} 版，生成于 ${dateTime(sheet.created_at)}，共 ${sheet.facts.length} 条事实` +
                (sheet.conflict_count > 0 ? `，其中 ${sheet.conflict_count} 条取值不同` : '') +
                (sheet.wording_diff_count > 0 ? `，${sheet.wording_diff_count} 条表述不同` : '') +
                (facts.data?.stale ? '。之后材料有变动，请重新生成' : '')
              }
            />
          )}
          {generate.error && <Alert type="error" showIcon message={errorMessage(generate.error)} />}
          <Space>
            <Button type="primary" loading={generate.isPending} onClick={() => generate.mutate()}>
              {sheet ? '重新生成事实底稿' : '生成事实底稿'}
            </Button>
            {sheet && <Link to={`/cases/${caseId}/facts`}>查看事实底稿</Link>}
            {sheet && <Link to={`/cases/${caseId}/precheck`}>材料预检</Link>}
            {sheet && <Link to={`/cases/${caseId}/ds160`}>DS-160 核对</Link>}
            {sheet && <Link to={`/cases/${caseId}/interview`}>模拟面签</Link>}
            {sheet && <Link to={`/cases/${caseId}/evaluation`}>评估报告</Link>}
          </Space>
        </Space>
      </Card>

      <CaseFormModal
        open={editing}
        editing={c}
        onClose={() => setEditing(false)}
        onSaved={() => {
          setEditing(false)
          void queryClient.invalidateQueries({ queryKey: keys.case(caseId) })
        }}
      />
    </Space>
  )
}
