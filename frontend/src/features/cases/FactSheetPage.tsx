import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Empty, Space, Spin, Table, Tag, Typography } from 'antd'
import { Link, useParams } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import { dateTime, keys } from './shared'
import type { CaseOut, Fact, FactSheetOut, FactSheetStatus } from './shared'

function Values({ fact }: { fact: Fact }) {
  return (
    <Space direction="vertical" size={6}>
      {fact.values.map((v) => (
        <div key={v.value}>
          <Typography.Text strong>{v.value}</Typography.Text>
          {v.sources.map((s) => (
            <div key={`${s.material_id}:${s.field_key}`}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                出自 {s.material_label}《{s.filename}》的"{s.field_label}"
                {s.value !== v.value ? `（原文写作：${s.value}）` : ''}
              </Typography.Text>
            </div>
          ))}
        </div>
      ))}
    </Space>
  )
}

/** 事实底稿：跨材料汇总的事实，每条带来源；取值不同的全部列出。 */
export default function FactSheetPage() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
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

  const sheet = facts.data?.sheet
  const error = found.error ?? facts.error ?? generate.error

  return (
    <Card
      title={
        <Space>
          <Link to="/">个案</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}`}>{found.data?.applicant_name ?? '…'}</Link>
          <span>/</span>
          <span>事实底稿</span>
        </Space>
      }
      extra={
        <Button loading={generate.isPending} onClick={() => generate.mutate()}>
          {sheet ? '重新生成' : '生成事实底稿'}
        </Button>
      }
    >
      <Space direction="vertical" style={{ width: '100%' }}>
        {error && <Alert type="error" showIcon message={errorMessage(error)} />}
        {facts.isLoading && <Spin />}
        {facts.data && !sheet && (
          <Empty description="还没有生成事实底稿。材料全部确认后，点右上角生成。" />
        )}
        {sheet && (
          <>
            <Typography.Text type="secondary">
              第 {sheet.version} 版，生成于 {dateTime(sheet.created_at)}，
              {sheet.basis === 'ds160' ? '基于 DS-160' : '基于原始材料'}，用到 {sheet.materials.length}{' '}
              份材料。
            </Typography.Text>
            {facts.data?.stale && (
              <Alert type="warning" showIcon message="生成之后材料有变动，这份底稿可能已经过时，请重新生成。" />
            )}
            {sheet.conflict_count > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`${sheet.conflict_count} 条事实在不同材料里取值不同，已全部列出。系统不替你判断哪个对，预检时会逐条提示。`}
              />
            )}
            {sheet.wording_diff_count > 0 && (
              <Alert
                type="info"
                showIcon
                message={`另有 ${sheet.wording_diff_count} 条描述性的内容（如出行目的、费用承担方）各材料措辞不同，不一定是矛盾，各种写法都已列出，请看一眼内容是否一致。`}
              />
            )}
            <Table<Fact>
              rowKey="key"
              size="middle"
              pagination={false}
              dataSource={sheet.facts}
              onRow={(f) => ({
                style: !f.conflict
                  ? undefined
                  : { background: f.kind === 'exact' ? '#fff2f0' : '#fffbe6' },
              })}
              columns={[
                { title: '分类', dataIndex: 'group', width: 130 },
                {
                  title: '事实',
                  width: 220,
                  render: (_, f) => (
                    <Space>
                      <span>{f.label}</span>
                      {f.conflict && f.kind === 'exact' && <Tag color="error">取值不同</Tag>}
                      {f.conflict && f.kind !== 'exact' && <Tag color="gold">表述不同</Tag>}
                      {f.kind === 'per_document' && f.values.length > 1 && <Tag>各文件各自的</Tag>}
                    </Space>
                  ),
                },
                { title: '取值和来源', render: (_, f) => <Values fact={f} /> },
              ]}
            />
          </>
        )}
      </Space>
    </Card>
  )
}
