import { DownloadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Empty, Radio, Space, Spin, Tag, Typography } from 'antd'
import { useEffect, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { NOTIFICATIONS_QUERY_KEY } from '../../app/layout/NotificationBell'
import './markdown.css'

type CaseOut = components['schemas']['CaseOut']
type EvaluationOut = components['schemas']['EvaluationOut']
type EvaluationBrief = components['schemas']['EvaluationBrief']
type EvaluationPageData = components['schemas']['Page_EvaluationBrief_']
type LatestOut = components['schemas']['LatestOut']
type SummaryOut = components['schemas']['SummaryOut']

const POLL_MS = 3000
const CONCLUSION_COLORS: Record<string, string> = {
  well_prepared: 'green',
  acceptable: 'orange',
  needs_coaching: 'red',
}
const RATING_COLORS: Record<string, string | undefined> = {
  good: 'green',
  fair: 'orange',
  poor: 'red',
  not_evaluated: undefined,
}

const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false })

function versionLabel(r: EvaluationBrief): string {
  const state =
    r.status === 'pending' ? '生成中' : r.status === 'failed' ? '失败' : (r.conclusion_label ?? '')
  return `第 ${r.version} 次 · ${dateTime(r.created_at)}${state ? ` · ${state}` : ''}`
}

function Summary({ summary }: { summary: SummaryOut }) {
  return (
    <Space direction="vertical" size={8}>
      <Space wrap>
        <Typography.Text strong>总体结论</Typography.Text>
        <Tag color={CONCLUSION_COLORS[summary.conclusion]}>{summary.conclusion_label}</Tag>
        <Tag color={summary.inconsistency_count ? 'red' : undefined}>
          与事实底稿不一致 {summary.inconsistency_count} 处
        </Tag>
        <Tag color={summary.risky_statement_count ? 'red' : undefined}>
          风险表述 {summary.risky_statement_count} 次
        </Tag>
      </Space>
      <Space wrap size={4}>
        {summary.dimensions.map((d) => (
          <Tag key={d.key} color={RATING_COLORS[d.rating]} title={d.note}>
            {d.label}：{d.rating_label}
          </Tag>
        ))}
      </Space>
    </Space>
  )
}

/**
 * 面签评估报告：打开时这场面试还没有报告就自动生成，看进度、看报告、下载 PDF、重新生成、翻看旧报告。
 * 路由里没有场次时，看该个案最近一场正常结束的仿真面试。
 */
export default function EvaluationPage() {
  const { caseId = '', sessionId: sessionInRoute } = useParams()
  const queryClient = useQueryClient()
  const [chosen, setChosen] = useState<string | null>(null)

  const found = useQuery({
    queryKey: ['cases', caseId],
    queryFn: () => api<CaseOut>(`/api/cases/${caseId}`),
  })
  const latest = useQuery({
    queryKey: ['evaluation', 'latest', caseId],
    queryFn: () => api<LatestOut>(`/api/evaluation/latest?case_id=${caseId}`),
    enabled: !sessionInRoute,
  })
  const sessionId = sessionInRoute ?? latest.data?.session_id ?? null

  // 这场面试还没有报告时，后端在这一步建一份并交给后台生成；已经有就原样返回，可以重复调。
  const ensured = useQuery({
    queryKey: ['evaluation', 'ensure', sessionId],
    queryFn: () =>
      api<EvaluationOut>('/api/evaluation/reports', {
        method: 'POST',
        json: { session_id: sessionId },
      }),
    enabled: sessionId !== null,
    staleTime: Infinity,
    retry: false,
  })
  const listKey = ['evaluation', 'reports', caseId, sessionId]
  const list = useQuery({
    queryKey: listKey,
    queryFn: () =>
      api<EvaluationPageData>(`/api/evaluation/reports?case_id=${caseId}&session_id=${sessionId}`),
    enabled: ensured.isSuccess,
  })
  const reports = list.data?.items ?? []
  const currentId = chosen ?? ensured.data?.id ?? null

  // 报告在后台生成，靠轮询取结果：没结束时每 3 秒查一次，结束后停。
  const report = useQuery({
    queryKey: ['evaluation', 'report', currentId],
    queryFn: () => api<EvaluationOut>(`/api/evaluation/reports/${currentId}`),
    enabled: currentId !== null,
    refetchInterval: (query) => (query.state.data?.status === 'pending' ? POLL_MS : false),
  })

  const regenerate = useMutation({
    mutationFn: () =>
      api<EvaluationOut>('/api/evaluation/reports', {
        method: 'POST',
        json: { session_id: sessionId, regenerate: true },
      }),
    onSuccess: (created) => {
      queryClient.setQueryData(['evaluation', 'report', created.id], created)
      setChosen(created.id)
      void queryClient.invalidateQueries({ queryKey: ['evaluation', 'reports', caseId] })
    },
  })

  const status = report.data?.status
  useEffect(() => {
    if (status === 'done' || status === 'failed') {
      // 结束时后端发了通知：让铃铛、报告列表、个案页的最近结论都刷新
      void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY })
      void queryClient.invalidateQueries({ queryKey: ['evaluation', 'reports', caseId] })
      void queryClient.invalidateQueries({ queryKey: ['evaluation', 'latest', caseId] })
    }
  }, [status, caseId, queryClient])

  const current = report.data
  const running =
    regenerate.isPending || status === 'pending' || reports.some((r) => r.status === 'pending')
  const error =
    found.error ?? latest.error ?? ensured.error ?? list.error ?? report.error ?? regenerate.error
  const noSession = !sessionInRoute && latest.isSuccess && sessionId === null

  return (
    <Card
      title={
        <Space>
          <Link to="/">个案</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}`}>{found.data?.applicant_name ?? '…'}</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}/interview`}>模拟面签</Link>
          <span>/</span>
          <span>评估报告</span>
        </Space>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          仿真模式的模拟面签结束后，对照事实底稿评估这场面试：回答与底稿是否一致、有没有容易引起误解的说法、
          每道题怎样说得更清楚。报告仅供参考，不代表真实面签的结果。训练模式不出评估报告。
        </Typography.Paragraph>

        {error && <Alert type="error" showIcon message={errorMessage(error)} />}
        {noSession && (
          <Empty
            description={
              <span>
                这个个案还没有正常结束的仿真模式面试。请先到
                <Link to={`/cases/${caseId}/interview`}>模拟面签</Link>完成一场。
              </span>
            }
          />
        )}
        {(latest.isLoading || ensured.isLoading) && <Spin />}

        {current && (
          <Space wrap>
            <Button
              disabled={running}
              loading={regenerate.isPending}
              onClick={() => regenerate.mutate()}
            >
              重新生成
            </Button>
            {current.status === 'done' && (
              <Button
                type="primary"
                icon={<DownloadOutlined />}
                href={`/api/evaluation/reports/${current.id}/pdf`}
              >
                下载 PDF
              </Button>
            )}
          </Space>
        )}

        {reports.length > 1 && (
          <Radio.Group
            value={currentId}
            onChange={(e) => setChosen(e.target.value)}
            optionType="button"
            options={reports.map((r) => ({ value: r.id, label: versionLabel(r) }))}
          />
        )}

        {current?.status === 'pending' && (
          <Space>
            <Spin size="small" />
            <span>正在生成评估报告，通常不到一分钟，完成后右上角会有通知……</span>
          </Space>
        )}
        {current?.status === 'failed' && (
          <Alert
            type="error"
            showIcon
            message="这份评估报告没有生成出来"
            description={current.error ?? '请重新生成。'}
          />
        )}
        {current?.status === 'done' && (
          <>
            {current.summary && <Summary summary={current.summary} />}
            <div className="evaluation-markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{current.markdown}</Markdown>
            </div>
          </>
        )}
      </Space>
    </Card>
  )
}
