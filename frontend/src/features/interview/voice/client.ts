/**
 * 语音面试在浏览器这一头的逻辑：和后端的 WebSocket 通道说话，指挥音频引擎。
 * 协议见后端 backend/app/interview/voice/router.py 开头的说明。
 *
 * 申请人打断面试官是在这里判的：面试官说话时麦克风里连续几帧够响，就立刻停播、清掉排队的音频，
 * 再告诉后端——不等后端点头，所以停得快。
 */
import type { Engine } from './engine'
import { NoiseFloor, rms, SpeechGate } from './vad'

export type Phase =
  | 'connecting' // 正在连
  | 'thinking' // 申请人说完了，面试官在想
  | 'speaking' // 面试官在说
  | 'listening' // 在听申请人说
  | 'reconnecting' // 断了，正在重连
  | 'ended' // 面试结束
  | 'failed' // 连不上或出了继续不了的错
  | 'replaced' // 这场面试在别的窗口打开了

export type Verdict = 'pass' | 'further_review' | 'fail'
export type CommandName = 'hint' | 'retry' | 'next' | 'end'

export interface CoachNote {
  kind: string
  text: string
}

export interface VoiceView {
  phase: Phase
  mode: 'simulation' | 'training' | null
  language: 'zh' | 'en' | null
  /** 训练模式才有：等回答（answer）还是等申请人看完点评（review）。 */
  awaiting: string | null
  /** 字幕：面试官正在说 / 刚说完的话。 */
  question: string
  /** 申请人正在说的话里已经识别出来的部分（比说话晚一两秒）。 */
  partial: string
  /** 申请人上一句话最后识别成的文字。 */
  heard: string
  /** 教练的点评，只在训练模式有。 */
  coach: CoachNote | null
  /** 周围一直比较吵（判断"说完了"会变难，提示申请人点按钮）。 */
  noisy: boolean
  /** 可以继续的提示（比如某个按钮现在不能用）。 */
  notice: string
  /** 继续不了的原因。 */
  error: string
  ended: { status: string; verdict: Verdict | null; recordingFileId: string | null } | null
}

export interface SocketLike {
  binaryType: string
  readyState: number
  // 用方法的写法声明，浏览器的 WebSocket 才能直接当它用
  onopen: ((event: never) => void) | null
  onmessage: ((event: never) => void) | null
  onclose: ((event: never) => void) | null
  send(data: string | Int16Array<ArrayBuffer>): void
  close(): void
}

export interface MetricEvent {
  t: number
  ev: string
  [key: string]: unknown
}

const OPEN = 1
const REPLACED = 4001
const RETRY_MS = [500, 1000, 2000, 3000, 5000]
const GIVE_UP_AFTER_MS = 120_000
const FATAL_WINDOW_MS = 2000
const LOST = '和服务器的连接断了，重连了两分钟也没连上。请检查网络后刷新页面，面试可以接着进行。'

/** 语音通道的地址：和页面同一个站点（开发时由前端开发服务器转给后端）。 */
export function voiceUrl(sessionId: string, location: Location = window.location): string {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
  return `${scheme}://${location.host}/api/interview/sessions/${sessionId}/voice`
}

export class VoiceClient {
  /** 事件流水（只在内存里），量延迟和排查问题用。仿真模式下里面也没有任何对话文字。 */
  readonly log: MetricEvent[] = []

  private view: VoiceView = {
    phase: 'connecting',
    mode: null,
    language: null,
    awaiting: null,
    question: '',
    partial: '',
    heard: '',
    coach: null,
    noisy: false,
    notice: '',
    error: '',
    ended: null,
  }
  private socket: SocketLike | null = null
  private closed = false
  private retries = 0
  private lostAt: number | null = null
  private retryTimer: ReturnType<typeof setTimeout> | null = null
  private errorAt: number | null = null

  private loudRms = 400
  private gate = new SpeechGate(800, 5)
  private bargeRms = 800
  private noiseFactor = 0
  private noise = new NoiseFloor()
  private lastLoudAt: number | null = null
  private rid: number | null = null // 面试官正在说的那段话
  private noBarge = false
  private dropRid: number | null = null // 被打断的那段话：后面还在路上的音频不要了

  private engine: Engine
  private makeSocket: () => SocketLike
  private onChange: (view: VoiceView) => void
  private wallClock: () => number

  constructor(
    engine: Engine,
    makeSocket: () => SocketLike,
    onChange: (view: VoiceView) => void,
    wallClock: () => number = () => Date.now(),
  ) {
    this.engine = engine
    this.makeSocket = makeSocket
    this.onChange = onChange
    this.wallClock = wallClock
    engine.onFrame = (frame, at) => this.onFrame(frame, at)
    engine.onPlaybackStart = (rid, at) => this.onPlaybackStart(rid, at)
    engine.onPlaybackEnd = (rid) => this.onPlaybackEnd(rid)
    engine.onUnderrun = (rid, gapMs) => this.mark('underrun', { rid, gap_ms: gapMs })
    this.connect()
  }

  get current(): VoiceView {
    return this.view
  }

  command(name: CommandName): void {
    this.set({ notice: '' })
    this.sendJson({ type: 'command', name })
  }

  /** 申请人点了"我说完了"：不等静音，马上交给面试官。 */
  done(): void {
    this.set({ notice: '' })
    this.sendJson({ type: 'done' })
  }

  /** 离开页面时调：断开连接，不再重连。音频引擎由调用方关。 */
  dispose(): void {
    this.closed = true
    if (this.retryTimer !== null) clearTimeout(this.retryTimer)
    this.engine.onFrame = this.engine.onPlaybackStart = this.engine.onPlaybackEnd = null
    this.engine.onUnderrun = null
    this.engine.clear()
    this.socket?.close()
  }

  // ---------- 连接 ----------

  private connect(): void {
    const socket = this.makeSocket()
    socket.binaryType = 'arraybuffer'
    this.socket = socket
    socket.onopen = () => this.mark('open')
    socket.onmessage = (event: { data: unknown }) => {
      if (socket !== this.socket) return
      if (typeof event.data === 'string') this.onMessage(JSON.parse(event.data))
      else if (event.data instanceof ArrayBuffer) this.onAudio(event.data)
    }
    socket.onclose = (event: { code: number }) => {
      if (socket === this.socket) this.onClose(event.code)
    }
  }

  private onClose(code: number): void {
    this.mark('close', { code })
    this.socket = null
    if (this.closed || this.view.phase === 'ended' || this.view.phase === 'failed') return
    this.engine.clear()
    this.rid = this.dropRid = null
    if (code === REPLACED) {
      this.closed = true
      this.set({ phase: 'replaced' })
      return
    }
    const now = this.wallClock()
    if (this.errorAt !== null && now - this.errorAt < FATAL_WINDOW_MS) {
      // 后端报了错随即关了连接：这是继续不了的错（没准备好、语音服务连不上……），重连也没用
      this.closed = true
      this.set({ phase: 'failed', error: this.view.error || this.view.notice, notice: '' })
      return
    }
    this.lostAt ??= now
    if (now - this.lostAt > GIVE_UP_AFTER_MS) {
      this.closed = true
      this.set({ phase: 'failed', error: LOST })
      return
    }
    this.set({ phase: 'reconnecting' })
    const wait = RETRY_MS[Math.min(this.retries, RETRY_MS.length - 1)]
    this.retries += 1
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null
      if (!this.closed) this.connect()
    }, wait)
  }

  private sendJson(message: Record<string, unknown>): void {
    if (this.socket?.readyState === OPEN) this.socket.send(JSON.stringify(message))
  }

  // ---------- 后端发来的 ----------

  private onMessage(message: Record<string, unknown>): void {
    const type = message.type
    if (type !== 'pong') this.mark(`recv:${String(type)}`, { rid: message.rid, value: message.value })
    switch (type) {
      case 'ready': {
        const vad = message.vad as Record<string, number>
        this.loudRms = vad.loud_rms
        this.gate = new SpeechGate(vad.barge_loud_rms, vad.barge_onset_frames)
        this.bargeRms = vad.barge_loud_rms
        this.noiseFactor = vad.noise_factor ?? 0
        this.retries = 0
        this.lostAt = null
        this.set({
          phase: 'thinking',
          mode: message.mode as VoiceView['mode'],
          language: message.language as VoiceView['language'],
          awaiting: (message.awaiting as string | null) ?? null,
          error: '',
        })
        break
      }
      case 'state':
        if (this.view.phase !== 'ended') {
          this.set({ phase: message.value === 'thinking' ? 'thinking' : 'listening' })
        }
        break
      case 'audio_start':
        this.rid = message.rid as number
        this.noBarge = message.no_barge === true
        this.gate.reset()
        this.set({
          phase: 'speaking',
          notice: '',
          ...(typeof message.text === 'string'
            ? { question: message.text, awaiting: (message.awaiting as string) ?? null, heard: '', partial: '' }
            : {}),
        })
        break
      case 'audio_end':
        if (message.rid !== this.dropRid) this.engine.finish(message.rid as number)
        break
      case 'clear':
        this.engine.clear()
        this.rid = null
        break
      case 'partial':
        this.set({ partial: String(message.text ?? '') })
        break
      case 'heard':
        this.set({ heard: String(message.text ?? ''), partial: '' })
        break
      case 'coach':
        this.set({
          coach: { kind: String(message.kind), text: String(message.text ?? '') },
          awaiting: (message.awaiting as string | null) ?? null,
          phase: this.view.phase === 'thinking' ? 'listening' : this.view.phase,
        })
        break
      case 'ended':
        this.closed = true
        this.set({
          phase: 'ended',
          ended: {
            status: String(message.status),
            verdict: (message.verdict as Verdict | null) ?? null,
            recordingFileId: (message.recording_file_id as string | null) ?? null,
          },
        })
        this.socket?.close()
        break
      case 'error':
        this.errorAt = this.wallClock()
        if (this.view.mode === null) this.set({ error: String(message.message ?? '') })
        else this.set({ notice: String(message.message ?? '') })
        break
    }
  }

  private onAudio(data: ArrayBuffer): void {
    if (this.rid === null || this.rid === this.dropRid) return
    this.engine.play(this.rid, data)
  }

  // ---------- 音频引擎报来的 ----------

  private onFrame(frame: Int16Array<ArrayBuffer>, at: number): void {
    const socket = this.socket
    if (socket?.readyState === OPEN) socket.send(frame)
    const level = rms(frame)
    if (level >= this.loudRms) this.lastLoudAt = at
    this.noise.feed(level)
    const raised = this.noise.level * this.noiseFactor
    const noisy = raised > this.loudRms * 1.5
    if (noisy !== this.view.noisy) this.set({ noisy })
    if (this.view.phase !== 'speaking' || this.noBarge || this.rid === null) return
    const since = this.gate.feed(level, at, Math.max(this.bargeRms, raised))
    if (since === null) return
    // 申请人开口了：先停播，再告诉后端
    const rid = this.rid
    this.engine.clear()
    this.dropRid = rid
    this.rid = null
    const stopMs = Math.round(this.engine.now() - since)
    this.sendJson({ type: 'barge', rid, stop_ms: stopMs })
    this.mark('barge', { rid, stop_ms: stopMs })
    this.set({ phase: 'listening' })
  }

  private onPlaybackStart(rid: number, at: number): void {
    const n1 = this.lastLoudAt === null ? null : Math.round(at - this.lastLoudAt)
    this.sendJson({ type: 'playback_start', rid, ...(n1 === null ? {} : { n1_ms: n1 }) })
    this.mark('playback_start', { rid, n1_ms: n1 })
  }

  private onPlaybackEnd(rid: number): void {
    this.sendJson({ type: 'playback_end', rid })
    this.mark('playback_end', { rid })
    if (this.rid === rid) this.rid = null
    if (this.view.phase === 'speaking') this.set({ phase: 'listening' })
  }

  // ---------- 小工具 ----------

  private set(patch: Partial<VoiceView>): void {
    this.view = { ...this.view, ...patch }
    if (patch.phase) this.mark('phase', { value: patch.phase })
    this.onChange(this.view)
  }

  private mark(ev: string, extra: Record<string, unknown> = {}): void {
    this.log.push({ t: Math.round(this.engine.now()), wall: this.wallClock(), ev, ...extra })
    if (this.log.length > 5000) this.log.splice(0, 1000)
  }
}
