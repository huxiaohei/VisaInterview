import { PlusOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Card, Table, Tag } from 'antd'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import CaseFormModal from './CaseFormModal'
import { dateRange, keys, purposeText } from './shared'
import type { CaseOut, CasePage } from './shared'

/** 首页：个案列表。 */
export default function CaseListPage() {
  const navigate = useNavigate()
  const [creating, setCreating] = useState(false)
  const cases = useQuery({ queryKey: keys.cases, queryFn: () => api<CasePage>('/api/cases') })

  return (
    <Card
      title="个案"
      extra={
        <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreating(true)}>
          新建个案
        </Button>
      }
    >
      {cases.error && <Alert type="error" showIcon message={errorMessage(cases.error)} />}
      <Table<CaseOut>
        rowKey="id"
        loading={cases.isLoading}
        dataSource={cases.data?.items ?? []}
        pagination={false}
        locale={{ emptyText: '还没有个案，点右上角"新建个案"开始' }}
        columns={[
          {
            title: '申请人',
            render: (_, c) => <Link to={`/cases/${c.id}`}>{c.applicant_name}</Link>,
          },
          {
            title: '部门 / 岗位',
            render: (_, c) =>
              [c.applicant_department, c.applicant_position].filter(Boolean).join(' / ') || '—',
          },
          { title: '出行目的', render: (_, c) => purposeText(c.purposes) },
          { title: '计划出行', render: (_, c) => dateRange(c.planned_start, c.planned_end) },
          { title: '首签', render: (_, c) => (c.is_first_time ? '是' : '否') },
          {
            title: '面签',
            render: (_, c) =>
              [c.interview_city, c.interview_date].filter(Boolean).join(' ') || '待定',
          },
          { title: '状态', render: (_, c) => <Tag color="blue">{c.status_label}</Tag> },
          { title: '下一步', dataIndex: 'next_step' },
        ]}
      />
      <CaseFormModal
        open={creating}
        onClose={() => setCreating(false)}
        onSaved={(saved) => {
          setCreating(false)
          void navigate(`/cases/${saved.id}`)
        }}
      />
    </Card>
  )
}
