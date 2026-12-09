import { DownloadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Empty, Input, Radio, Space, Spin, Tag, Typography } from 'antd'
import { useEffect, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { NOTIFICATIONS_QUERY_KEY } from '../../app/layout/NotificationBell'
import './markdown.css'

type CaseOut = components['schemas']['CaseOut']
type FactSheetStatus = components['schemas']['FactSheetStatus']
type PrecheckOut = components['schemas']['PrecheckOut']
type PrecheckBrief = components['schemas']['PrecheckBrief']
type PrecheckPage = components['schemas']['Page_PrecheckBrief_']

const POLL_MS = 3000
const LEVELS = [
  { key: 'high', label: '高', color: 'red' },
  { key: 'medium', label: '中', color: 'orange' },
  { key: 'low', label: '低', color: 'blue' },
] as const

const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false })

function Counts({ report }: { report: PrecheckBrief }) {
  return (
    <Space size={4}>
      {LEVELS.map((l) => (
        <Tag key={l.key} color={report.issue_counts[l.key] ? l.color : undefined}>
          {l.label} {report.issue_counts[l.key] ?? 0}
        </Tag>
      ))}
    </Space>
  )
}

function versionLabel(r: PrecheckBrief): string {
  const state = r.status === 'pending' ? '进行中' : r.status === 'failed' ? '失败' : ''
  return `第 ${r.version} 次 · ${dateTime(r.created_at)}${state ? ` · ${state}` : ''}`
}

/** 材料预检：发起、看进度、看报告、下载 PDF、重新预检、翻看旧报告。 */
export default function PrecheckPage() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
  const [note, setNote] = useState('')
  const [chosen, setChosen] = useState<string | null>(null)

  const found = useQuery({
    queryKey: ['cases', caseId],
    queryFn: () => api<CaseOut>(`/api/cases/${caseId}`),
  })
  const facts = useQuery({
    queryKey: ['facts', caseId],
    queryFn: () => api<FactSheetStatus>(`/api/facts?case_id=${caseId}`),
  })
  const listKey = ['precheck', 'reports', caseId]
  const list = useQuery({
    queryKey: listKey,
    queryFn: () => api<PrecheckPage>(`/api/precheck/reports?case_id=${caseId}`),
  })
  const reports = list.data?.items ?? []
  const currentId = chosen ?? reports[0]?.id ?? null

  // 报告在后台生成，靠轮询取结果：没结束时每 3 秒查一次，结束后停。
  const report = useQuery({
    queryKey: ['precheck', 'report', currentId],
    queryFn: () => api<PrecheckOut>(`/api/precheck/reports/${currentId}`),
    enabled: currentId !== null,
    refetchInterval: (query) => (query.state.data?.status === 'pending' ? POLL_MS : false),
  })

  const start = useMutation({
    mutationFn: () =>
      api<PrecheckOut>('/api/precheck/reports', {
        method: 'POST',
        json: { case_id: caseId, note },
      }),
    onSuccess: (created) => {
      queryClient.setQueryData(['precheck', 'report', created.id], created)
      setChosen(created.id)
      setNote('')
      void queryClient.invalidateQueries({ queryKey: listKey })
    },
  })

  const status = report.data?.status
  useEffect(() => {
    if (status === 'done' || status === 'failed') {
      // 结束时后端发了通知、可能推进了个案状态：让铃铛、个案、报告列表都刷新
      void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY })
      void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
      void queryClient.invalidateQueries({ queryKey: ['precheck', 'reports', caseId] })
    }
  }, [status, caseId, queryClient])

  const hasSheet = Boolean(facts.data?.sheet)
  const running = start.isPending || reports.some((r) => r.status === 'pending') || status === 'pending'
  const error = found.error ?? facts.error ?? list.error ?? report.error ?? start.error
  const current = report.data

  return (
    <Card
      title={
        <Space>
          <Link to="/">个案</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}`}>{found.data?.applicant_name ?? '…'}</Link>
          <span>/</span>
          <span>材料预检</span>
        </Space>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          对照事实底稿和各份材料的原文，检查缺漏、材料之间的矛盾、不合要求的地方和容易引起误解的表述，
          并指出签证官可能关注的点。报告仅供参考；材料改过并重新生成事实底稿后，可以重新预检，旧报告会保留。
        </Typography.Paragraph>

        {facts.data && !hasSheet && (
          <Alert
            type="warning"
            showIcon
            message="还没有事实底稿，不能预检"
            description={
              <span>
                请先到<Link to={`/cases/${caseId}`}>个案页</Link>确认全部材料并生成事实底稿。
              </span>
            }
          />
        )}
        {error && <Alert type="error" showIcon message={errorMessage(error)} />}

        <Input.TextArea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="补充说明（可不填）：想让预检知道的情况，例如“签证照片下周补”"
          autoSize={{ minRows: 1, maxRows: 4 }}
          maxLength={2000}
          disabled={!hasSheet || running}
        />
        <Space wrap>
          <Button
            type="primary"
            disabled={!hasSheet || running}
            loading={start.isPending}
            onClick={() => start.mutate()}
          >
            {reports.length > 0 ? '重新预检' : '开始预检'}
          </Button>
          {current?.status === 'done' && (
            <Button icon={<DownloadOutlined />} href={`/api/precheck/reports/${current.id}/pdf`}>
              下载 PDF
            </Button>
          )}
        </Space>

        {reports.length > 1 && (
          <Radio.Group
            value={currentId}
            onChange={(e) => setChosen(e.target.value)}
            optionType="button"
            options={reports.map((r) => ({ value: r.id, label: versionLabel(r) }))}
          />
        )}

        {list.isLoading && <Spin />}
        {list.data && reports.length === 0 && hasSheet && (
          <Empty description="还没有做过预检。点上面的“开始预检”。" />
        )}

        {current?.status === 'pending' && (
          <Space>
            <Spin size="small" />
            <span>正在生成预检报告，通常需要一到三分钟，可以先去做别的，完成后右上角会有通知……</span>
          </Space>
        )}
        {current?.status === 'failed' && (
          <Alert
            type="error"
            showIcon
            message={`第 ${current.version} 次预检没有完成`}
            description={current.error ?? '请重新预检。'}
          />
        )}
        {current?.status === 'done' && (
          <>
            <Space wrap>
              <Typography.Text type="secondary">
                第 {current.version} 次预检，依据事实底稿第 {current.fact_sheet_version} 版
              </Typography.Text>
              <Counts report={current} />
            </Space>
            {current.stale && (
              <Alert
                type="warning"
                showIcon
                message="这份报告生成之后，事实底稿已经更新。要看最新材料的检查结果，请重新预检。"
              />
            )}
            <div className="report-markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{current.markdown}</Markdown>
            </div>
          </>
        )}
      </Space>
    </Card>
  )
}
