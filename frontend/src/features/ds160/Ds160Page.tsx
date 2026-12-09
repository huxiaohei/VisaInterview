import { CopyOutlined, DownloadOutlined, UploadOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Card,
  Collapse,
  Empty,
  Input,
  Radio,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  Upload,
} from 'antd'
import type { UploadFile } from 'antd'
import { useEffect, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useParams } from 'react-router-dom'
import remarkGfm from 'remark-gfm'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { NOTIFICATIONS_QUERY_KEY } from '../../app/layout/NotificationBell'
import '../precheck/markdown.css'

type CaseOut = components['schemas']['CaseOut']
type FactSheetStatus = components['schemas']['FactSheetStatus']
type FileOut = components['schemas']['FileOut']
type CheckOut = components['schemas']['CheckOut']
type CheckBrief = components['schemas']['CheckBrief']
type CheckPage = components['schemas']['Page_CheckBrief_']
type Diff = components['schemas']['Diff']
type Decision = NonNullable<Diff['decision']>

const POLL_MS = 3000
const ACCEPT = '.pdf,.jpg,.jpeg,.png'
const KINDS: Record<Diff['kind'], { label: string; color: string }> = {
  mismatch: { label: '信息不一致', color: 'red' },
  missing: { label: 'DS-160 漏填', color: 'orange' },
  extra: { label: 'DS-160 多出', color: 'purple' },
  spelling: { label: '译法或拼写', color: 'blue' },
}

const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false })

function versionLabel(c: CheckBrief): string {
  const state =
    c.status === 'pending' ? '进行中' : c.status === 'failed' ? '失败' : c.confirmed_at ? '已确认' : ''
  return `第 ${c.version} 次 · ${dateTime(c.created_at)}${state ? ` · ${state}` : ''}`
}

/** 一项差异的选择：以哪边为准；选"以材料为准"时可以写明应改成什么。 */
function DecisionCell(props: {
  diff: Diff
  disabled: boolean
  onDecide: (decision: Decision | null, correctValue?: string) => void
}) {
  const { diff, disabled, onDecide } = props
  const [value, setValue] = useState(diff.correct_value)
  return (
    <Space direction="vertical" size={4}>
      <Radio.Group
        value={diff.decision}
        disabled={disabled}
        onChange={(e) => onDecide(e.target.value as Decision)}
      >
        <Space direction="vertical" size={0}>
          <Radio value="ds160">以 DS-160 为准</Radio>
          <Radio value="materials">以材料为准</Radio>
        </Space>
      </Radio.Group>
      {diff.decision === 'materials' && (
        <Input
          size="small"
          value={value}
          disabled={disabled}
          maxLength={500}
          placeholder="应改为（不填就按材料的值）"
          onChange={(e) => setValue(e.target.value)}
          onBlur={() => {
            if (value.trim() !== diff.correct_value) onDecide('materials', value.trim())
          }}
        />
      )}
      <Space size={4}>
        {diff.inherited && diff.decision && <Tag>沿用上次的选择</Tag>}
        {diff.decision && !disabled && (
          <Button type="link" size="small" style={{ padding: 0 }} onClick={() => onDecide(null)}>
            清除选择
          </Button>
        )}
      </Space>
    </Space>
  )
}

/** DS-160 核对：上传、看差异、逐项选择、修改清单、重新核对、读要点摘要并确认。 */
export default function Ds160Page() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
  const [files, setFiles] = useState<UploadFile[]>([])
  const [note, setNote] = useState('')
  const [chosen, setChosen] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  const found = useQuery({
    queryKey: ['cases', caseId],
    queryFn: () => api<CaseOut>(`/api/cases/${caseId}`),
  })
  const facts = useQuery({
    queryKey: ['facts', caseId],
    queryFn: () => api<FactSheetStatus>(`/api/facts?case_id=${caseId}`),
  })
  const listKey = ['ds160', 'checks', caseId]
  const list = useQuery({
    queryKey: listKey,
    queryFn: () => api<CheckPage>(`/api/ds160/checks?case_id=${caseId}`),
  })
  const checks = list.data?.items ?? []
  const currentId = chosen ?? checks[0]?.id ?? null

  // 核对和要点摘要都在后台生成，靠轮询取结果：没结束时每 3 秒查一次，结束后停。
  const check = useQuery({
    queryKey: ['ds160', 'check', currentId],
    queryFn: () => api<CheckOut>(`/api/ds160/checks/${currentId}`),
    enabled: currentId !== null,
    refetchInterval: (query) => {
      const data = query.state.data
      return data?.status === 'pending' || data?.summary_status === 'pending' ? POLL_MS : false
    },
  })

  const accept = (updated: CheckOut) => {
    queryClient.setQueryData(['ds160', 'check', updated.id], updated)
    void queryClient.invalidateQueries({ queryKey: listKey })
  }

  // 两步：先把每个文件传上去拿到 file_id，再用它们发起核对
  const start = useMutation({
    mutationFn: async () => {
      const ids: string[] = []
      for (const f of files) {
        const form = new FormData()
        form.append('file', f.originFileObj as File)
        form.append('case_id', caseId)
        ids.push((await api<FileOut>('/api/files', { method: 'POST', body: form })).id)
      }
      return api<CheckOut>('/api/ds160/checks', {
        method: 'POST',
        json: { case_id: caseId, file_ids: ids, note },
      })
    },
    onSuccess: (created) => {
      accept(created)
      setChosen(created.id)
      setFiles([])
      setNote('')
      void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
    },
  })
  const decide = useMutation({
    mutationFn: (v: { diffId: string; decision: Decision | null; correctValue?: string }) =>
      api<CheckOut>(`/api/ds160/checks/${currentId}/diffs/${v.diffId}`, {
        method: 'PUT',
        json: v.correctValue
          ? { decision: v.decision, correct_value: v.correctValue }
          : { decision: v.decision },
      }),
    onSuccess: (updated) => {
      accept(updated)
      setCopied(false)
    },
  })
  const retrySummary = useMutation({
    mutationFn: () => api<CheckOut>(`/api/ds160/checks/${currentId}/summary`, { method: 'POST' }),
    onSuccess: accept,
  })
  const confirm = useMutation({
    mutationFn: () => api<CheckOut>(`/api/ds160/checks/${currentId}/confirm`, { method: 'POST' }),
    onSuccess: (updated) => {
      accept(updated)
      // 事实底稿换了版本，个案状态也推进了
      void queryClient.invalidateQueries({ queryKey: ['facts', caseId] })
      void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
    },
  })

  const current = check.data
  const stage = current ? `${current.status}:${current.summary_status}` : ''
  useEffect(() => {
    if (stage && !stage.startsWith('pending')) {
      // 后台做完一步会发通知：让铃铛、个案、核对列表都刷新
      void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY })
      void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
      void queryClient.invalidateQueries({ queryKey: ['ds160', 'checks', caseId] })
    }
  }, [stage, caseId, queryClient])

  const hasSheet = Boolean(facts.data?.sheet)
  const running =
    start.isPending || checks.some((c) => c.status === 'pending') || current?.status === 'pending'
  const error =
    found.error ??
    facts.error ??
    list.error ??
    check.error ??
    start.error ??
    decide.error ??
    retrySummary.error ??
    confirm.error
  const editable = Boolean(current?.is_latest && !current.confirmed_at)
  const settled = current?.status === 'done' && current.undecided_count + current.to_fix_count === 0

  const copy = async () => {
    if (!current) return
    await navigator.clipboard.writeText(current.amendment_text)
    setCopied(true)
  }

  return (
    <Card
      title={
        <Space>
          <Link to="/">个案</Link>
          <span>/</span>
          <Link to={`/cases/${caseId}`}>{found.data?.applicant_name ?? '…'}</Link>
          <span>/</span>
          <span>DS-160 核对</span>
        </Space>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
          DS-160 由旅行社代填，签证官主要依据它提问。把旅行社发来的草稿或确认页传上来（PDF
          或截图，可以多页、多个文件），系统会逐栏读出来，和你已确认的材料逐项对照，列出不一样的地方。
          每项差异由你核实后选择以哪边为准；需要旅行社改的会汇成一份修改清单。全部处理完后，
          读一遍表上内容的中文摘要并确认属实。
        </Typography.Paragraph>

        {facts.data && !hasSheet && (
          <Alert
            type="warning"
            showIcon
            message="还没有事实底稿，不能核对"
            description={
              <span>
                请先到<Link to={`/cases/${caseId}`}>个案页</Link>确认全部材料并生成事实底稿。
              </span>
            }
          />
        )}
        {error && <Alert type="error" showIcon message={errorMessage(error)} />}

        <Upload
          multiple
          accept={ACCEPT}
          fileList={files}
          beforeUpload={() => false}
          onChange={(info) => setFiles(info.fileList)}
          disabled={!hasSheet || running}
        >
          <Button icon={<UploadOutlined />} disabled={!hasSheet || running}>
            选择 DS-160 文件（PDF 或截图，按页序）
          </Button>
        </Upload>
        <Input.TextArea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="留言（可不填）：想让核对知道的情况，例如“这是旅行社改过的第二稿”"
          autoSize={{ minRows: 1, maxRows: 4 }}
          maxLength={2000}
          disabled={!hasSheet || running}
        />
        <Space wrap>
          <Button
            type="primary"
            disabled={!hasSheet || running || files.length === 0}
            loading={start.isPending}
            onClick={() => start.mutate()}
          >
            {checks.length > 0 ? '重新上传并核对' : '开始核对'}
          </Button>
          {current?.status === 'done' && (
            <Button icon={<DownloadOutlined />} href={`/api/ds160/checks/${current.id}/pdf`}>
              下载 PDF
            </Button>
          )}
        </Space>

        {checks.length > 1 && (
          <Radio.Group
            value={currentId}
            onChange={(e) => setChosen(e.target.value)}
            optionType="button"
            options={checks.map((c) => ({ value: c.id, label: versionLabel(c) }))}
          />
        )}

        {list.isLoading && <Spin />}
        {list.data && checks.length === 0 && hasSheet && (
          <Empty description="还没有核对过。选择 DS-160 文件后点“开始核对”。" />
        )}

        {current?.status === 'pending' && (
          <Space>
            <Spin size="small" />
            <span>
              正在读取 DS-160 并和材料逐项对照，通常需要两到四分钟，可以先去做别的，完成后右上角会有通知……
            </span>
          </Space>
        )}
        {current?.status === 'failed' && (
          <Alert
            type="error"
            showIcon
            message={`第 ${current.version} 次核对没有完成`}
            description={current.error ?? '请重新上传核对。'}
          />
        )}

        {current?.status === 'done' && (
          <>
            <Typography.Text type="secondary">
              第 {current.version} 次核对：{current.files.map((f) => f.filename).join('、')}
              ，对照事实底稿第 {current.fact_sheet_version} 版，共 {current.diff_count} 项差异
            </Typography.Text>
            {!current.is_latest && (
              <Alert type="info" showIcon message="这是旧的核对记录，只能查看。要操作请切到最新的一次。" />
            )}
            {current.stale && (
              <Alert
                type="warning"
                showIcon
                message="这次核对之后，材料的事实底稿已经更新。要按最新材料对照，请重新上传核对。"
              />
            )}
            {current.form_notes && (
              <Alert type="warning" showIcon message="读取文件时的说明" description={current.form_notes} />
            )}

            {current.diff_count === 0 ? (
              <Alert type="success" showIcon message="没有发现 DS-160 与材料之间的差异。" />
            ) : (
              <>
                {current.is_latest && !current.confirmed_at && !settled && (
                  <Alert
                    type="info"
                    showIcon
                    message={[
                      current.undecided_count > 0
                        ? `还有 ${current.undecided_count} 项差异没有选择。请逐项核实实际情况后选择以哪边为准。`
                        : '',
                      current.to_fix_count > 0
                        ? `${current.to_fix_count} 项选了“以材料为准”：把下面的修改清单交给旅行社，等旅行社改好后重新上传核对。`
                        : '',
                    ]
                      .filter(Boolean)
                      .join('')}
                  />
                )}
                <Table<Diff>
                  rowKey="id"
                  size="small"
                  pagination={false}
                  dataSource={current.diffs}
                  columns={[
                    { title: '字段', dataIndex: 'field', width: '18%' },
                    { title: 'DS-160 的值', dataIndex: 'ds160_value', width: '20%' },
                    { title: '原始材料的值', dataIndex: 'material_value', width: '24%' },
                    {
                      title: '差异类型',
                      width: '16%',
                      render: (_, d) => (
                        <Space direction="vertical" size={2}>
                          <Tag color={KINDS[d.kind].color}>{KINDS[d.kind].label}</Tag>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {d.note}
                          </Typography.Text>
                        </Space>
                      ),
                    },
                    {
                      title: '以哪边为准',
                      render: (_, d) => (
                        <DecisionCell
                          key={`${d.id}:${d.correct_value}`}
                          diff={d}
                          disabled={!editable || decide.isPending}
                          onDecide={(decision, correctValue) =>
                            decide.mutate({ diffId: d.id, decision, correctValue })
                          }
                        />
                      ),
                    },
                  ]}
                />
              </>
            )}

            {current.amendment_text && (
              <Card
                type="inner"
                title="给旅行社的修改清单"
                extra={
                  <Button icon={<CopyOutlined />} onClick={() => void copy()}>
                    {copied ? '已复制，可以粘贴给旅行社了' : '复制修改清单'}
                  </Button>
                }
              >
                <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontFamily: 'inherit' }}>
                  {current.amendment_text}
                </pre>
              </Card>
            )}

            {settled && (
              <Card type="inner" title="DS-160 要点摘要">
                <Space direction="vertical" style={{ width: '100%' }}>
                  {current.summary_status === 'pending' && (
                    <Space>
                      <Spin size="small" />
                      <span>正在生成要点摘要，大约一分钟……</span>
                    </Space>
                  )}
                  {(current.summary_status === 'failed' || current.summary_status === 'none') && (
                    <Space>
                      {current.summary_status === 'failed' && (
                        <Typography.Text type="danger">要点摘要没有生成出来。</Typography.Text>
                      )}
                      {current.is_latest && (
                        <Button loading={retrySummary.isPending} onClick={() => retrySummary.mutate()}>
                          重新生成摘要
                        </Button>
                      )}
                    </Space>
                  )}
                  {current.summary_status === 'done' && (
                    <>
                      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
                        下面是你的 DS-160 上实际写的内容的中文概括，只反映表上写了什么。签证官会依据这张表提问，
                        请逐项读一遍。全部属实再确认；有不属实的地方不要确认，联系旅行社修改后重新上传核对。
                      </Typography.Paragraph>
                      <div className="report-markdown">
                        <Markdown remarkPlugins={[remarkGfm]}>{current.summary_markdown}</Markdown>
                      </div>
                      {current.confirmed_at ? (
                        <Alert
                          type="success"
                          showIcon
                          message={`已于 ${dateTime(current.confirmed_at)} 确认属实。事实底稿已更新为第 ${current.confirmed_fact_sheet_version} 版（基于 DS-160），后面的模拟面签以它为准。`}
                          description={<Link to={`/cases/${caseId}/facts`}>查看事实底稿</Link>}
                        />
                      ) : (
                        current.is_latest && (
                          <Button type="primary" loading={confirm.isPending} onClick={() => confirm.mutate()}>
                            已阅读并确认属实
                          </Button>
                        )
                      )}
                    </>
                  )}
                </Space>
              </Card>
            )}

            <div className="report-markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{current.markdown}</Markdown>
            </div>

            <Collapse
              items={[
                {
                  key: 'form',
                  label: `从 DS-160 上读出的全部栏目（${current.form.length} 栏）`,
                  children: (
                    <Table
                      rowKey={(f) => `${f.section}:${f.label}:${f.key}`}
                      size="small"
                      pagination={false}
                      dataSource={current.form}
                      columns={[
                        { title: '所在部分', dataIndex: 'section', width: '22%' },
                        {
                          title: '栏目',
                          width: '34%',
                          render: (_, f) => `${f.label_zh}（${f.label}）`,
                        },
                        { title: '表上填的', render: (_, f) => f.value || '（未填）' },
                      ]}
                    />
                  ),
                },
              ]}
            />
          </>
        )}
      </Space>
    </Card>
  )
}
