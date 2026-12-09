import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Checkbox, Input, List, Radio, Space, Spin, Tag, Typography } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'

type CaseOut = components['schemas']['CaseOut']
type FactSheetStatus = components['schemas']['FactSheetStatus']
type InterviewOptions = components['schemas']['InterviewOptions']
type SessionOut = components['schemas']['SessionOut']
type SessionBrief = components['schemas']['SessionBrief']
type SessionPage = components['schemas']['Page_SessionBrief_']
type Mode = SessionOut['mode']
type Language = 'zh' | 'en'
type Command = 'hint' | 'retry' | 'next' | 'end'

const POLL_MS = 2000
const MODE_LABELS: Record<Mode, string> = { simulation: '仿真', training: '训练' }
const VERDICT_LABELS = { pass: '通过', further_review: '需进一步了解', fail: '未通过' } as const
const VERDICT_TYPES = { pass: 'success', further_review: 'warning', fail: 'error' } as const
const STATUS_LABELS: Record<SessionOut['status'], string> = {
  preparing: '准备中',
  ready: '待开始',
  in_progress: '进行中',
  finished: '已结束',
  aborted: '提前结束',
  failed: '准备失败',
}
const ROLE_LABELS = { interviewer: '面试官', applicant: '我', coach: '教练' } as const
const KIND_LABELS: Record<string, string> = { feedback: '点评', hint: '提示' }

const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false })

function briefLabel(s: SessionBrief): string {
  const verdict = s.verdict ? ` · ${VERDICT_LABELS[s.verdict]}` : ''
  const language = s.language === 'en' ? 'English' : '中文'
  return `${dateTime(s.created_at)} · ${MODE_LABELS[s.mode]} · ${language} · ${STATUS_LABELS[s.status]}${verdict}`
}

/** 一条对话。申请人的话靠右，面试官和教练的靠左。 */
function Bubble({ message }: { message: SessionOut['messages'][number] }) {
  const mine = message.role === 'applicant'
  const coach = message.role === 'coach'
  return (
    <div style={{ display: 'flex', justifyContent: mine ? 'flex-end' : 'flex-start' }}>
      <div
        style={{
          maxWidth: '75%',
          padding: '8px 12px',
          borderRadius: 8,
          whiteSpace: 'pre-wrap',
          background: mine ? '#e6f4ff' : coach ? '#fffbe6' : '#f5f5f5',
        }}
      >
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {ROLE_LABELS[message.role]}
          {KIND_LABELS[message.kind] && <Tag style={{ marginLeft: 8 }}>{KIND_LABELS[message.kind]}</Tag>}
        </Typography.Text>
        <div>{message.text}</div>
      </div>
    </div>
  )
}

/** 模拟面签（文字版）：选模式和语言，开始，一问一答。 */
export default function InterviewPage() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
  const [mode, setMode] = useState<Mode>('simulation')
  const [language, setLanguage] = useState<Language>('zh')
  const [categories, setCategories] = useState<string[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [text, setText] = useState('')
  const started = useRef<string | null>(null)
  const bottom = useRef<HTMLDivElement | null>(null)

  const found = useQuery({
    queryKey: ['cases', caseId],
    queryFn: () => api<CaseOut>(`/api/cases/${caseId}`),
  })
  const facts = useQuery({
    queryKey: ['facts', caseId],
    queryFn: () => api<FactSheetStatus>(`/api/facts?case_id=${caseId}`),
  })
  const options = useQuery({
    queryKey: ['interview', 'options'],
    queryFn: () => api<InterviewOptions>('/api/interview/options'),
  })
  const listKey = ['interview', 'sessions', caseId]
  const list = useQuery({
    queryKey: listKey,
    queryFn: () => api<SessionPage>(`/api/interview/sessions?case_id=${caseId}`),
  })
  const sessionKey = ['interview', 'session', currentId]
  // 面试策略在后台生成：准备中时每 2 秒查一次
  const session = useQuery({
    queryKey: sessionKey,
    queryFn: () => api<SessionOut>(`/api/interview/sessions/${currentId}`),
    enabled: currentId !== null,
    refetchInterval: (query) => (query.state.data?.status === 'preparing' ? POLL_MS : false),
  })
  const current = currentId ? session.data : undefined

  const put = (s: SessionOut) => {
    queryClient.setQueryData(['interview', 'session', s.id], s)
    if (s.status !== 'in_progress') void queryClient.invalidateQueries({ queryKey: listKey })
  }
  const create = useMutation({
    mutationFn: () =>
      api<SessionOut>('/api/interview/sessions', {
        method: 'POST',
        json: { case_id: caseId, mode, language, categories: mode === 'training' ? categories : [] },
      }),
    onSuccess: (s) => {
      put(s)
      setCurrentId(s.id)
    },
  })
  const start = useMutation({
    mutationFn: (id: string) => api<SessionOut>(`/api/interview/sessions/${id}/start`, { method: 'POST' }),
    onSuccess: (s) => {
      put(s)
      void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
    },
  })
  const answer = useMutation({
    mutationFn: (said: string) =>
      api<SessionOut>(`/api/interview/sessions/${currentId}/answer`, {
        method: 'POST',
        json: { text: said },
      }),
    onSuccess: (s) => {
      put(s)
      setText('')
    },
  })
  const command = useMutation({
    mutationFn: (name: Command) =>
      api<SessionOut>(`/api/interview/sessions/${currentId}/command`, {
        method: 'POST',
        json: { command: name },
      }),
    onSuccess: put,
  })

  // 策略准备好就自动开始（面试官问第一题）；每场只触发一次
  const status = current?.status
  const startSession = start.mutate
  useEffect(() => {
    if (status === 'ready' && currentId && started.current !== currentId) {
      started.current = currentId
      startSession(currentId)
    }
  }, [status, currentId, startSession])

  const messageCount = current?.messages.length ?? 0
  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: 'nearest' })
  }, [messageCount])

  const hasSheet = Boolean(facts.data?.sheet)
  const busy = answer.isPending || command.isPending || start.isPending
  const error =
    found.error ?? facts.error ?? list.error ?? session.error ?? create.error ?? start.error ??
    answer.error ?? command.error
  const training = current?.mode === 'training'
  const inProgress = status === 'in_progress'
  const send = () => {
    const said = text.trim()
    if (said && !busy) answer.mutate(said)
  }
  const leave = () => {
    setCurrentId(null)
    setText('')
    void queryClient.invalidateQueries({ queryKey: listKey })
  }

  return (
    <Card
      title={
        <Space>
          <Link to="/">个案</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}`}>{found.data?.applicant_name ?? '…'}</Link>
          <span>/</span>
          <span>模拟面签</span>
        </Space>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        {error && <Alert type="error" showIcon message={errorMessage(error)} />}

        {currentId === null && (
          <>
            <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
              文字版的模拟面签。仿真模式按真实面签的方式连续提问，中途不给提示和评价，结束时给出模拟结论；
              训练模式可以选题目类别，每答一题都有点评，可以重答，也可以要提示。模拟结论只是练习结果，不代表真实签证结果。
            </Typography.Paragraph>
            {facts.data && !hasSheet && (
              <Alert
                type="warning"
                showIcon
                message="还没有事实底稿，不能开始模拟面签"
                description={
                  <span>
                    请先到<Link to={`/cases/${caseId}`}>个案页</Link>确认全部材料并生成事实底稿。
                  </span>
                }
              />
            )}
            <Space wrap>
              <span>模式</span>
              <Radio.Group
                value={mode}
                onChange={(e) => setMode(e.target.value)}
                options={[
                  { value: 'simulation', label: '仿真' },
                  { value: 'training', label: '训练' },
                ]}
              />
            </Space>
            <Space wrap>
              <span>语言</span>
              <Radio.Group
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
                options={[
                  { value: 'zh', label: '中文' },
                  { value: 'en', label: 'English' },
                ]}
              />
            </Space>
            {mode === 'training' && (
              <Space wrap align="start">
                <span>题目类别（不选就是全部）</span>
                <Checkbox.Group
                  value={categories}
                  onChange={(v) => setCategories(v as string[])}
                  options={(options.data?.categories ?? []).map((c) => ({ value: c.key, label: c.label }))}
                />
              </Space>
            )}
            <Button
              type="primary"
              disabled={!hasSheet}
              loading={create.isPending}
              onClick={() => create.mutate()}
            >
              开始面试
            </Button>

            {(list.data?.items.length ?? 0) > 0 && (
              <List
                size="small"
                header="以前的场次"
                dataSource={list.data?.items ?? []}
                renderItem={(s) => (
                  <List.Item
                    actions={[
                      <Button key="open" type="link" size="small" onClick={() => setCurrentId(s.id)}>
                        {s.status === 'in_progress' ? '查看并继续' : '查看'}
                      </Button>,
                    ]}
                  >
                    {briefLabel(s)}
                  </List.Item>
                )}
              />
            )}
          </>
        )}

        {currentId !== null && (
          <>
            <Space wrap>
              {current && (
                <>
                  <Tag color="blue">{MODE_LABELS[current.mode]}</Tag>
                  <Tag>{current.language === 'en' ? 'English' : '中文'}</Tag>
                  <Tag>{STATUS_LABELS[current.status]}</Tag>
                </>
              )}
              <Button size="small" onClick={leave}>
                返回
              </Button>
            </Space>
            {current?.based_on_ds160 === false && (
              <Alert
                type="info"
                showIcon
                message="本场未基于 DS-160：还没有确认 DS-160 填写内容，提问以材料生成的事实底稿为准。"
              />
            )}
            {(session.isLoading || status === 'preparing' || status === 'ready') && (
              <Space>
                <Spin size="small" />
                <span>正在准备这场面试，通常需要半分钟到一分钟……</span>
              </Space>
            )}
            {status === 'failed' && (
              <Alert
                type="error"
                showIcon
                message="这场面试没有准备成功"
                description={current?.error ?? '请返回后重新开始。'}
              />
            )}

            {current && current.messages.length > 0 && (
              <Space direction="vertical" size="small" style={{ width: '100%' }}>
                {current.messages.map((m, n) => (
                  <Bubble key={n} message={m} />
                ))}
                <div ref={bottom} />
              </Space>
            )}

            {inProgress && (
              <>
                {busy && (
                  <Space>
                    <Spin size="small" />
                    <span>{training ? '请稍等……' : '面试官正在听……'}</span>
                  </Space>
                )}
                {current?.awaiting === 'answer' && (
                  <Input.TextArea
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    onPressEnter={(e) => {
                      if (!e.shiftKey) {
                        e.preventDefault()
                        send()
                      }
                    }}
                    placeholder="输入你的回答，回车发送（Shift + 回车换行）"
                    autoSize={{ minRows: 2, maxRows: 6 }}
                    maxLength={4000}
                    disabled={busy}
                  />
                )}
                <Space wrap>
                  {current?.awaiting === 'answer' && (
                    <Button type="primary" disabled={busy || !text.trim()} onClick={send}>
                      发送
                    </Button>
                  )}
                  {training && current?.awaiting === 'answer' && (
                    <Button disabled={busy} onClick={() => command.mutate('hint')}>
                      提示
                    </Button>
                  )}
                  {training && current?.awaiting === 'review' && (
                    <Button disabled={busy} onClick={() => command.mutate('retry')}>
                      重答
                    </Button>
                  )}
                  {training && (
                    <Button
                      type={current?.awaiting === 'review' ? 'primary' : 'default'}
                      disabled={busy}
                      onClick={() => command.mutate('next')}
                    >
                      下一题
                    </Button>
                  )}
                  <Button danger disabled={busy} onClick={() => command.mutate('end')}>
                    结束面试
                  </Button>
                </Space>
              </>
            )}

            {status === 'finished' && current?.verdict && (
              <Alert
                type={VERDICT_TYPES[current.verdict]}
                showIcon
                message={`模拟结论：${VERDICT_LABELS[current.verdict]}`}
                description="这是本场模拟练习的结论，不代表真实签证结果。"
              />
            )}
            {status === 'finished' && !current?.verdict && (
              <Alert type="info" showIcon message="本场训练已结束。" />
            )}
            {status === 'aborted' && (
              <Alert type="info" showIcon message="本场已提前结束，没有模拟结论。" />
            )}
          </>
        )}
      </Space>
    </Card>
  )
}
