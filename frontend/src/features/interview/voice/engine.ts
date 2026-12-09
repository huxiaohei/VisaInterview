/**
 * 浏览器这一头的音频：采麦克风、播面试官的声音。
 *
 * 全部是 24kHz 单声道 16 位 PCM，麦克风按 20 毫秒一帧（480 个采样）交出去，没人说话时也照样出帧
 * （后端按帧数计时）。麦克风打开了回声消除，外放时面试官的声音不会被当成申请人在说话。
 * 采音和播放用同一个 AudioContext，所以"申请人最后一次出声"和"面试官的声音开始播放"是同一个时钟。
 */

export const RATE = 24000
export const FRAME_SAMPLES = 480
/**
 * 一段话的第一块音频晚这么久再开始播。合成服务先给 0.2 秒的一小块，第二块要再过 0.3–0.45 秒才到
 * （2026-12-08 实测），马上播会在开头断一下；先攒一点再播，代价是回应晚这么多。
 */
export const START_LEAD_SECONDS = 0.25

export interface Engine {
  /** 一帧麦克风音频；at 是 now() 口径的毫秒数。 */
  onFrame: ((frame: Int16Array<ArrayBuffer>, at: number) => void) | null
  /** 一段话的第一帧真正开始播放了。 */
  onPlaybackStart: ((rid: number, at: number) => void) | null
  /** 一段话播完了（被 clear 掉的不算）。 */
  onPlaybackEnd: ((rid: number) => void) | null
  /** 播着播着断档了（下一块音频来晚了）：gapMs 是断了多久。 */
  onUnderrun: ((rid: number, gapMs: number) => void) | null
  now(): number
  /** 排队播放一块音频。 */
  play(rid: number, pcm: ArrayBuffer): void
  /** 这段话的音频都给完了。 */
  finish(rid: number): void
  /** 现在没有在播、也没有排着队的音频。 */
  idle(): boolean
  /** 立刻停止播放并清空排队的音频。 */
  clear(): void
  /** 播一声提示音（检测扬声器用）。 */
  beep(): void
  close(): void
}

const CAPTURE_WORKLET = `
class Capture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.buf = new Int16Array(${FRAME_SAMPLES})
    this.n = 0
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    const len = ch ? ch.length : 128
    for (let i = 0; i < len; i++) {
      const s = ch ? Math.max(-1, Math.min(1, ch[i])) : 0
      this.buf[this.n++] = s < 0 ? s * 32768 : s * 32767
      if (this.n === ${FRAME_SAMPLES}) {
        this.port.postMessage(this.buf.slice(0))
        this.n = 0
      }
    }
    return true
  }
}
registerProcessor('capture', Capture)
`

export class MicError extends Error {}

/** 申请麦克风并建好采音和播放。必须在用户点击之后调（浏览器不让页面自己出声）。 */
export async function createEngine(): Promise<Engine> {
  if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === 'undefined') {
    throw new MicError('这个浏览器不支持语音面试，请用新版的 Chrome 或 Edge。')
  }
  let stream: MediaStream
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    })
  } catch (error) {
    const name = error instanceof DOMException ? error.name : ''
    if (name === 'NotAllowedError' || name === 'SecurityError') {
      throw new MicError('没有麦克风权限。请在浏览器地址栏左侧允许本页面使用麦克风，然后重新检测。')
    }
    if (name === 'NotFoundError') throw new MicError('没有找到麦克风，请接好麦克风后重新检测。')
    throw new MicError('打不开麦克风，请确认它没有被别的程序占用，然后重新检测。')
  }
  const ctx = new AudioContext({ sampleRate: RATE, latencyHint: 'interactive' })
  await ctx.resume()
  const url = URL.createObjectURL(new Blob([CAPTURE_WORKLET], { type: 'application/javascript' }))
  try {
    await ctx.audioWorklet.addModule(url)
  } finally {
    URL.revokeObjectURL(url)
  }
  return new WebAudioEngine(ctx, stream)
}

class WebAudioEngine implements Engine {
  onFrame: Engine['onFrame'] = null
  onPlaybackStart: Engine['onPlaybackStart'] = null
  onPlaybackEnd: Engine['onPlaybackEnd'] = null
  onUnderrun: Engine['onUnderrun'] = null

  private capture: AudioWorkletNode
  private source: MediaStreamAudioSourceNode
  private playing = new Set<AudioBufferSourceNode>()
  private nextAt = 0
  private rid: number | null = null // 正在播（或排着队）的那段话
  private finished = false
  private started = false // 这段话已经开始播了（开始播放只报一次）
  private carry: Uint8Array | null = null // 上一块剩下的半个采样
  private startTimer: ReturnType<typeof setTimeout> | null = null

  private ctx: AudioContext
  private stream: MediaStream

  constructor(ctx: AudioContext, stream: MediaStream) {
    this.ctx = ctx
    this.stream = stream
    this.source = ctx.createMediaStreamSource(stream)
    this.capture = new AudioWorkletNode(ctx, 'capture', { numberOfInputs: 1, numberOfOutputs: 0 })
    this.capture.port.onmessage = (event: MessageEvent<Int16Array<ArrayBuffer>>) => {
      this.onFrame?.(event.data, this.now())
    }
    this.source.connect(this.capture)
  }

  now(): number {
    return this.ctx.currentTime * 1000
  }

  play(rid: number, pcm: ArrayBuffer): void {
    if (this.rid !== rid) {
      this.clear()
      this.rid = rid
    }
    let bytes = new Uint8Array(pcm)
    if (this.carry) {
      const joined = new Uint8Array(this.carry.length + bytes.length)
      joined.set(this.carry)
      joined.set(bytes, this.carry.length)
      bytes = joined
      this.carry = null
    }
    if (bytes.length % 2 === 1) {
      this.carry = bytes.slice(bytes.length - 1)
      bytes = bytes.slice(0, bytes.length - 1)
    }
    if (bytes.length === 0) return
    const samples = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2)
    const buffer = this.ctx.createBuffer(1, samples.length, RATE)
    const out = buffer.getChannelData(0)
    for (let i = 0; i < samples.length; i++) out[i] = samples[i] / 32768
    const node = this.ctx.createBufferSource()
    node.buffer = buffer
    node.connect(this.ctx.destination)
    const now = this.ctx.currentTime
    const first = !this.started
    if (!first && this.nextAt < now) this.onUnderrun?.(rid, Math.round((now - this.nextAt) * 1000))
    const at = first ? now + START_LEAD_SECONDS : Math.max(now + 0.02, this.nextAt)
    this.started = true
    this.nextAt = at + buffer.duration
    this.playing.add(node)
    node.onended = () => {
      this.playing.delete(node)
      this.maybeEnded(rid)
    }
    node.start(at)
    if (first) {
      this.startTimer = setTimeout(() => {
        this.startTimer = null
        if (this.rid === rid) this.onPlaybackStart?.(rid, at * 1000)
      }, Math.max(0, (at - this.ctx.currentTime) * 1000))
    }
  }

  finish(rid: number): void {
    if (this.rid !== rid) return
    this.finished = true
    this.maybeEnded(rid)
  }

  private maybeEnded(rid: number): void {
    if (this.rid === rid && this.finished && this.playing.size === 0) {
      this.rid = null
      this.finished = false
      this.started = false
      this.onPlaybackEnd?.(rid)
    }
  }

  idle(): boolean {
    return this.playing.size === 0
  }

  clear(): void {
    this.rid = null
    this.finished = false
    this.started = false
    this.carry = null
    this.nextAt = 0
    if (this.startTimer !== null) clearTimeout(this.startTimer)
    this.startTimer = null
    for (const node of this.playing) {
      node.onended = null
      try {
        node.stop()
      } catch {
        // 还没开始播的节点 stop 会报错，不用管
      }
      node.disconnect()
    }
    this.playing.clear()
  }

  beep(): void {
    const osc = this.ctx.createOscillator()
    const gain = this.ctx.createGain()
    osc.frequency.value = 660
    gain.gain.value = 0.2
    osc.connect(gain).connect(this.ctx.destination)
    osc.start()
    osc.stop(this.ctx.currentTime + 0.6)
  }

  close(): void {
    this.clear()
    this.onFrame = this.onPlaybackStart = this.onPlaybackEnd = this.onUnderrun = null
    this.capture.port.onmessage = null
    this.source.disconnect()
    for (const track of this.stream.getTracks()) track.stop()
    void this.ctx.close()
  }
}
