import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Card,
  Checkbox,
  List,
  Popconfirm,
  Progress,
  Radio,
  Space,
  Spin,
  Switch,
  Tag,
  Typography,
} from 'antd'
import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, errorMessage } from '../../api/client'
import type { components } from '../../api/schema'
import { VoiceClient, voiceUrl, type CommandName, type Phase, type VoiceView } from './voice/client'
import { createEngine, MicError, type Engine } from './voice/engine'
import { rms } from './voice/vad'

type CaseOut = components['schemas']['CaseOut']
type FactSheetStatus = components['schemas']['FactSheetStatus']
type InterviewOptions = components['schemas']['InterviewOptions']
type SessionOut = components['schemas']['SessionOut']
type SessionBrief = components['schemas']['SessionBrief']
type SessionPage = components['schemas']['Page_SessionBrief_']
type VoiceCheck = components['schemas']['VoiceCheck']
type VoiceInfo = components['schemas']['VoiceInfo']
type Mode = SessionOut['mode']
type Language = 'zh' | 'en'
type Step = 'setup' | 'check' | 'brief' | 'live' | 'result'

const POLL_MS = 2000
const MIC_LOUD_RMS = 400 // 和后端判"有人说话"的门槛一致
const MIC_LOUD_FRAMES = 10
const SLOW_BACKEND_MS = 200
const SLOW_UPSTREAM_MS = 400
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
const PHASE_LABELS: Record<Phase, string> = {
  connecting: '连接中',
  thinking: '思考中',
  speaking: '说话中',
  listening: '聆听中',
  reconnecting: '连接断开，正在重连',
  ended: '面试结束',
  failed: '无法继续',
  replaced: '已在别的窗口打开',
}
const PHASE_COLORS: Partial<Record<Phase, string>> = {
  thinking: '#faad14',
  speaking: '#1677ff',
  listening: '#52c41a',
}
const KIND_LABELS: Record<string, string> = { feedback: '点评', hint: '提示' }

const dateTime = (iso: string) => new Date(iso).toLocaleString('zh-CN', { hour12: false })
const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`

function briefLabel(s: SessionBrief): string {
  const verdict = s.verdict ? ` · ${VERDICT_LABELS[s.verdict]}` : ''
  const language = s.language === 'en' ? 'English' : '中文'
  return `${dateTime(s.created_at)} · ${MODE_LABELS[s.mode]} · ${language} · ${STATUS_LABELS[s.status]}${verdict}`
}

/** 量几次浏览器到后端的往返，取中位数（毫秒）。量不出来返回 null。 */
async function measureBackend(): Promise<number | null> {
  const samples: number[] = []
  try {
    for (let i = 0; i < 5; i++) {
      const t0 = performance.now()
      await api('/api/interview/voice/ping')
      samples.push(performance.now() - t0)
    }
  } catch {
    return null
  }
  samples.sort((a, b) => a - b)
  return Math.round(samples[Math.floor(samples.length / 2)])
}

function CheckLine({ ok, label, children }: { ok: boolean | null; label: string; children?: React.ReactNode }) {
  return (
    <div>
      <Space wrap>
        <Tag color={ok === null ? 'default' : ok ? 'success' : 'warning'}>
          {ok === null ? '待检测' : ok ? '正常' : '注意'}
        </Tag>
        <strong>{label}</strong>
        {children}
      </Space>
    </div>
  )
}

/** 模拟面签（语音版）：选模式和语言 → 检测设备 → 说明 → 语音面试 → 结论和录音。 */
export default function VoiceInterviewPage() {
  const { caseId = '' } = useParams()
  const queryClient = useQueryClient()
  const [step, setStep] = useState<Step>('setup')
  const [mode, setMode] = useState<Mode>('simulation')
  const [language, setLanguage] = useState<Language>('zh')
  const [categories, setCategories] = useState<string[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)

  // 设备检测
  const engineRef = useRef<Engine | null>(null)
  const [engineReady, setEngineReady] = useState(false)
  const [micError, setMicError] = useState('')
  const [opening, setOpening] = useState(false)
  const [micLevel, setMicLevel] = useState(0)
  const [micOk, setMicOk] = useState(false)
  const [beeped, setBeeped] = useState(false)
  const [speakerOk, setSpeakerOk] = useState(false)
  const [backendMs, setBackendMs] = useState<number | null | undefined>(undefined)

  // 面试中
  const clientRef = useRef<VoiceClient | null>(null)
  const [wantStart, setWantStart] = useState(false)
  const [view, setView] = useState<VoiceView | null>(null)
  const [elapsed, setElapsed] = useState(0)
  const [subtitles, setSubtitles] = useState(true)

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
  const session = useQuery({
    queryKey: ['interview', 'session', currentId],
    queryFn: () => api<SessionOut>(`/api/interview/sessions/${currentId}`),
    enabled: currentId !== null && step !== 'live',
    refetchInterval: (query) => (query.state.data?.status === 'preparing' ? POLL_MS : false),
  })
  const current = currentId ? session.data : undefined
  const voiceCheck = useQuery({
    queryKey: ['interview', 'voice', 'check'],
    queryFn: () => api<VoiceCheck>('/api/interview/voice/check'),
    enabled: step === 'check',
    staleTime: 0,
  })
  const voiceInfo = useQuery({
    queryKey: ['interview', 'voice', currentId],
    queryFn: () => api<VoiceInfo>(`/api/interview/sessions/${currentId}/voice`),
    enabled: currentId !== null && step === 'result',
  })

  const create = useMutation({
    mutationFn: () =>
      api<SessionOut>('/api/interview/sessions', {
        method: 'POST',
        json: { case_id: caseId, mode, language, categories: mode === 'training' ? categories : [] },
      }),
    onSuccess: (s) => {
      queryClient.setQueryData(['interview', 'session', s.id], s)
      setCurrentId(s.id)
      setStep('check')
    },
  })

  // 进检测这一步时量一次到后端的网络延迟
  useEffect(() => {
    if (step !== 'check') return
    let cancelled = false
    void measureBackend().then((ms) => {
      if (!cancelled) setBackendMs(ms)
    })
    return () => {
      cancelled = true
    }
  }, [step])

  // 离开页面：断开连接，关掉麦克风
  useEffect(
    () => () => {
      clientRef.current?.dispose()
      engineRef.current?.close()
    },
    [],
  )

  const openDevices = async () => {
    setOpening(true)
    setMicError('')
    try {
      const engine = await createEngine()
      let loud = 0
      let frames = 0
      engine.onFrame = (frame) => {
        const level = rms(frame)
        if (level >= MIC_LOUD_RMS && ++loud === MIC_LOUD_FRAMES) setMicOk(true)
        if (++frames % 5 === 0) setMicLevel(level)
      }
      engineRef.current = engine
      setEngineReady(true)
    } catch (error) {
      setMicError(error instanceof MicError ? error.message : '打不开麦克风，请重新检测。')
    } finally {
      setOpening(false)
    }
  }

  // 点了开始、策略也准备好了，就接通语音通道
  const status = current?.status
  useEffect(() => {
    const engine = engineRef.current
    if (!wantStart || !currentId || !engine || clientRef.current) return
    if (status !== 'ready' && status !== 'in_progress') return
    const client = new VoiceClient(engine, () => new WebSocket(voiceUrl(currentId)), setView)
    clientRef.current = client
    // 事件流水留在内存里，量延迟和排查问题时从控制台看
    ;(window as unknown as { __voiceMetrics?: unknown }).__voiceMetrics = client.log
    setView(client.current)
    setStep('live')
  }, [wantStart, currentId, status])

  useEffect(() => {
    if (step !== 'live') return
    const startedAt = Date.now()
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [step])

  // 面试结束（或继续不了）：结束语播完后关麦克风，转到结论
  const phase = view?.phase
  useEffect(() => {
    if (step !== 'live' || (phase !== 'ended' && phase !== 'failed' && phase !== 'replaced')) return
    const engine = engineRef.current
    const finish = () => {
      clientRef.current?.dispose()
      clientRef.current = null
      engine?.close()
      engineRef.current = null
      setEngineReady(false)
      setWantStart(false)
      if (phase === 'ended') {
        void queryClient.invalidateQueries({ queryKey: ['interview'] })
        void queryClient.invalidateQueries({ queryKey: ['cases', caseId] })
        setStep('result')
      }
    }
    if (!engine || engine.idle() || phase !== 'ended') {
      finish()
      return
    }
    engine.onPlaybackEnd = finish
    const fallback = setTimeout(finish, 20_000)
    return () => clearTimeout(fallback)
  }, [step, phase, caseId, queryClient])

  const leave = () => {
    clientRef.current?.dispose()
    clientRef.current = null
    engineRef.current?.close()
    engineRef.current = null
    setEngineReady(false)
    setMicOk(false)
    setSpeakerOk(false)
    setBeeped(false)
    setMicLevel(0)
    setWantStart(false)
    setView(null)
    setElapsed(0)
    setBackendMs(undefined)
    setCurrentId(null)
    setStep('setup')
    void queryClient.invalidateQueries({ queryKey: listKey })
  }
  const send = (name: CommandName) => clientRef.current?.command(name)

  const hasSheet = Boolean(facts.data?.sheet)
  const error = found.error ?? facts.error ?? list.error ?? session.error ?? create.error
  const configured = voiceCheck.data?.configured
  const upstreamMs = voiceCheck.data?.upstream_ms ?? null
  const textUrl = `/cases/${caseId}/interview?text=1`
  const sessionMode = view?.mode ?? current?.mode ?? mode
  const training = sessionMode === 'training'
  const live = view && step === 'live' ? view : null
  const talking = live && (live.phase === 'thinking' || live.phase === 'speaking' || live.phase === 'listening')
  const ended = view?.ended ?? null
  const finalStatus = ended?.status ?? current?.status
  const verdict = ended?.verdict ?? current?.verdict ?? null
  const recordingId = voiceInfo.data?.recording_file_id ?? ended?.recordingFileId ?? null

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

        {step === 'setup' && (
          <>
            <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
              语音模拟面签：面试官用语音提问，你对着麦克风回答。仿真模式按真实面签的方式连续提问，中途不给提示和评价，
              结束时给出模拟结论；训练模式可以选题目类别，每答一题都有点评，可以重答，也可以要提示。
              模拟结论只是练习结果，不代表真实签证结果。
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
            <Button type="primary" disabled={!hasSheet} loading={create.isPending} onClick={() => create.mutate()}>
              下一步：检测设备
            </Button>

            {(list.data?.items.length ?? 0) > 0 && (
              <List
                size="small"
                header="以前的场次"
                dataSource={list.data?.items ?? []}
                renderItem={(s) => {
                  const open = s.status === 'in_progress' || s.status === 'ready' || s.status === 'preparing'
                  return (
                    <List.Item
                      actions={[
                        <Button
                          key="open"
                          type="link"
                          size="small"
                          onClick={() => {
                            setCurrentId(s.id)
                            setStep(open ? 'check' : 'result')
                          }}
                        >
                          {open ? '继续' : '查看'}
                        </Button>,
                      ]}
                    >
                      {briefLabel(s)}
                    </List.Item>
                  )
                }}
              />
            )}
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              麦克风用不了？可以<Link to={textUrl}>改用文字版</Link>。
            </Typography.Text>
          </>
        )}

        {step !== 'setup' && (
          <Space wrap>
            <Tag color="blue">{MODE_LABELS[sessionMode]}</Tag>
            <Tag>{(view?.language ?? current?.language ?? language) === 'en' ? 'English' : '中文'}</Tag>
            {step !== 'live' && (
              <Button size="small" onClick={leave}>
                返回
              </Button>
            )}
          </Space>
        )}

        {step === 'check' && (
          <>
            <Typography.Title level={5} style={{ margin: 0 }}>
              检测设备
            </Typography.Title>
            <Typography.Text type="secondary">
              建议戴耳机，在安静的地方进行。不戴耳机也可以，面试官的声音不会被当成你在说话。
              周围比较吵时，每次说完点“我说完了”，面试官就会马上回应。
            </Typography.Text>
            {micError && <Alert type="error" showIcon message={micError} />}
            {!engineReady && (
              <Button type="primary" loading={opening} onClick={() => void openDevices()}>
                开始检测
              </Button>
            )}
            <CheckLine ok={engineReady ? (micOk ? true : null) : null} label="麦克风">
              {engineReady && !micOk && <span>请对着麦克风说一句话……</span>}
              {engineReady && micOk && <span>听到你的声音了</span>}
              {engineReady && (
                <Progress
                  percent={Math.min(100, Math.round((micLevel / 3000) * 100))}
                  showInfo={false}
                  size="small"
                  style={{ width: 160 }}
                />
              )}
            </CheckLine>
            <CheckLine ok={speakerOk ? true : null} label="扬声器">
              <Button
                size="small"
                disabled={!engineReady}
                onClick={() => {
                  engineRef.current?.beep()
                  setBeeped(true)
                }}
              >
                播放测试音
              </Button>
              {beeped && !speakerOk && (
                <Button size="small" type="primary" onClick={() => setSpeakerOk(true)}>
                  听到了
                </Button>
              )}
              {beeped && !speakerOk && <span>没听到？请检查音量和输出设备后再播放一次。</span>}
            </CheckLine>
            <CheckLine
              ok={
                backendMs === undefined || voiceCheck.isLoading
                  ? null
                  : backendMs !== null &&
                    backendMs <= SLOW_BACKEND_MS &&
                    configured === true &&
                    upstreamMs !== null &&
                    upstreamMs <= SLOW_UPSTREAM_MS
              }
              label="网络"
            >
              {backendMs === undefined || voiceCheck.isLoading ? (
                <Spin size="small" />
              ) : (
                <span>
                  到服务器 {backendMs === null ? '连不上' : `${backendMs} 毫秒`}
                  {configured && `，服务器到语音服务 ${upstreamMs === null ? '连不上' : `${upstreamMs} 毫秒`}`}
                </span>
              )}
            </CheckLine>
            {configured === false && (
              <Alert
                type="error"
                showIcon
                message="语音服务还没有配置，暂时不能用语音面试"
                description={
                  <span>
                    请联系系统负责人，或<Link to={textUrl}>改用文字版</Link>。
                  </span>
                }
              />
            )}
            {backendMs !== undefined && backendMs !== null && backendMs > SLOW_BACKEND_MS && (
              <Alert
                type="warning"
                showIcon
                message={`到服务器的网络延迟偏高（${backendMs} 毫秒），面试官的回应会比平时慢。可以换个网络再试，也可以继续。`}
              />
            )}
            {backendMs === null && (
              <Alert type="warning" showIcon message="连不上服务器，请检查网络后点“返回”重新进入。" />
            )}
            {configured && (upstreamMs === null || upstreamMs > SLOW_UPSTREAM_MS) && !voiceCheck.isLoading && (
              <Alert
                type="warning"
                showIcon
                message={
                  upstreamMs === null
                    ? '服务器现在连不上语音服务，面试可能开始不了。请稍后再试，或联系系统负责人。'
                    : `服务器到语音服务的网络延迟偏高（${upstreamMs} 毫秒），面试官的回应会比平时慢。`
                }
              />
            )}
            <Button
              type="primary"
              disabled={!engineReady || !micOk || !speakerOk || configured !== true}
              onClick={() => setStep('brief')}
            >
              下一步
            </Button>
          </>
        )}

        {step === 'brief' && (
          <>
            <Typography.Title level={5} style={{ margin: 0 }}>
              开始前请了解
            </Typography.Title>
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              <li>
                真实面签的节奏：在窗口前站着进行，通常只有两三分钟；签证官问得快，一个问题接一个问题，
                回答太长会被打断。回答要直接、简短、和材料一致。
              </li>
              {training ? (
                <li>
                  本次是训练：全程语音，面试官的问题和教练的点评会显示成文字；每答完一题有点评，可以重答、
                  看提示或进入下一题。
                </li>
              ) : (
                <li>
                  本次是仿真：全程语音，中途没有提示和评价；界面上会显示面试官的话和系统听到的你的话（可以关掉）。
                  面试官说话时你可以直接开口打断，你说得太久面试官也会打断你；结束时给出模拟结论。
                </li>
              )}
              <li>
                录音告知：本场面试全程录音（你和面试官的声音），录音和文字记录保存在系统里，
                结束后可以在本页回放，能打开本系统的同事也能听到。不同意录音请不要开始。
              </li>
            </ul>
            {current?.based_on_ds160 === false && (
              <Alert
                type="info"
                showIcon
                message="本场未基于 DS-160：还没有确认 DS-160 填写内容，提问以材料生成的事实底稿为准。"
              />
            )}
            {status === 'failed' && (
              <Alert
                type="error"
                showIcon
                message="这场面试没有准备成功"
                description={current?.error ?? '请返回后重新开始。'}
              />
            )}
            {wantStart && status === 'preparing' && (
              <Space>
                <Spin size="small" />
                <span>正在准备这场面试，通常需要半分钟到一分钟，准备好后自动开始……</span>
              </Space>
            )}
            <Button
              type="primary"
              size="large"
              loading={wantStart}
              disabled={status === 'failed'}
              onClick={() => setWantStart(true)}
            >
              开始面试
            </Button>
          </>
        )}

        {live && (
          <>
            <div style={{ textAlign: 'center', padding: '32px 0' }}>
              <div
                data-testid="voice-phase"
                style={{ fontSize: 32, fontWeight: 600, color: PHASE_COLORS[live.phase] ?? '#8c8c8c' }}
              >
                {PHASE_LABELS[live.phase]}
              </div>
              <div data-testid="voice-timer" style={{ fontSize: 20, marginTop: 8, fontVariantNumeric: 'tabular-nums' }}>
                {clock(elapsed)}
              </div>
            </div>
            {live.error && <Alert type="error" showIcon message={live.error} />}
            {live.phase === 'replaced' && (
              <Alert type="warning" showIcon message="这场面试已经在别的窗口打开了，这里不再继续。" />
            )}
            {live.notice && <Alert type="warning" showIcon message={live.notice} />}

            {talking && live.phase === 'listening' && (
              <Space direction="vertical" align="center" style={{ width: '100%' }}>
                <Button type="primary" size="large" onClick={() => clientRef.current?.done()}>
                  我说完了
                </Button>
                <Typography.Text type="secondary">
                  {live.noisy
                    ? '周围有点吵，系统不容易判断你什么时候说完。说完请点“我说完了”。'
                    : '说完停一下面试官就会回应，也可以点“我说完了”。'}
                </Typography.Text>
              </Space>
            )}

            {talking && (
              <Space direction="vertical" size="small" style={{ width: '100%' }}>
                <Switch
                  size="small"
                  checked={subtitles}
                  onChange={setSubtitles}
                  checkedChildren="显示文字"
                  unCheckedChildren="显示文字"
                  aria-label="显示文字"
                  style={{ alignSelf: 'flex-end' }}
                />
                {subtitles && live.question && (
                  <div>
                    <Typography.Text type="secondary">面试官</Typography.Text>
                    <div>{live.question}</div>
                  </div>
                )}
                {subtitles && (live.partial || live.heard) && (
                  <div>
                    <Typography.Text type="secondary">{live.partial ? '你正在说' : '听到你说'}</Typography.Text>
                    <div>{live.partial || live.heard}</div>
                  </div>
                )}
                {training && live.coach && (
                  <div style={{ background: '#fffbe6', padding: '8px 12px', borderRadius: 8, whiteSpace: 'pre-wrap' }}>
                    <Typography.Text type="secondary">
                      教练<Tag style={{ marginLeft: 8 }}>{KIND_LABELS[live.coach.kind] ?? live.coach.kind}</Tag>
                    </Typography.Text>
                    <div>{live.coach.text}</div>
                  </div>
                )}
              </Space>
            )}

            {talking && (
              <Space wrap style={{ justifyContent: 'center', width: '100%' }}>
                {training && live.awaiting === 'answer' && <Button onClick={() => send('hint')}>提示</Button>}
                {training && live.awaiting === 'review' && <Button onClick={() => send('retry')}>重答</Button>}
                {training && (
                  <Button type={live.awaiting === 'review' ? 'primary' : 'default'} onClick={() => send('next')}>
                    下一题
                  </Button>
                )}
                <Popconfirm
                  title="现在结束这场面试？"
                  okText="结束"
                  cancelText="继续面试"
                  onConfirm={() => send('end')}
                >
                  <Button danger>结束面试</Button>
                </Popconfirm>
              </Space>
            )}
            {!talking && live.phase !== 'ended' && live.phase !== 'connecting' && live.phase !== 'reconnecting' && (
              <Space wrap>
                <Button onClick={leave}>返回</Button>
                <Link to={textUrl}>改用文字版</Link>
              </Space>
            )}
          </>
        )}

        {step === 'result' && (
          <>
            {session.isLoading && !ended && <Spin />}
            {finalStatus === 'finished' && verdict && (
              <Alert
                type={VERDICT_TYPES[verdict]}
                showIcon
                message={`模拟结论：${VERDICT_LABELS[verdict]}`}
                description="这是本场模拟练习的结论，不代表真实签证结果。"
              />
            )}
            {finalStatus === 'finished' && !verdict && <Alert type="info" showIcon message="本场训练已结束。" />}
            {finalStatus === 'aborted' && <Alert type="info" showIcon message="本场已提前结束，没有模拟结论。" />}
            {recordingId ? (
              <div>
                <div style={{ marginBottom: 4 }}>
                  本场录音
                  {voiceInfo.data?.recording_seconds != null &&
                    `（${clock(Math.round(voiceInfo.data.recording_seconds))}）`}
                </div>
                <audio
                  data-testid="voice-recording"
                  controls
                  preload="metadata"
                  src={`/api/files/${recordingId}/content`}
                  style={{ width: '100%' }}
                />
              </div>
            ) : (
              !voiceInfo.isLoading && <Typography.Text type="secondary">这一场没有录音。</Typography.Text>
            )}
            {(finalStatus === 'finished' || finalStatus === 'aborted') && currentId && (
              <Link to={`/cases/${caseId}/interview/${currentId}/report`}>查看本场评估报告</Link>
            )}
            <Typography.Text type="secondary">
              这一场的文字记录可以在<Link to={textUrl}>文字版页面</Link>的“以前的场次”里查看。
            </Typography.Text>
          </>
        )}
      </Space>
    </Card>
  )
}
