import type { SocketLike } from '../client'
import type { Engine } from '../engine'

export class FakeEngine implements Engine {
  onFrame: Engine['onFrame'] = null
  onPlaybackStart: Engine['onPlaybackStart'] = null
  onPlaybackEnd: Engine['onPlaybackEnd'] = null
  onUnderrun: Engine['onUnderrun'] = null
  time = 0
  played: Array<{ rid: number; bytes: number }> = []
  finished: number[] = []
  clears = 0
  beeps = 0
  closed = false

  now() {
    return this.time
  }
  play(rid: number, pcm: ArrayBuffer) {
    this.played.push({ rid, bytes: pcm.byteLength })
  }
  finish(rid: number) {
    this.finished.push(rid)
  }
  idle() {
    return true
  }
  clear() {
    this.clears += 1
  }
  beep() {
    this.beeps += 1
  }
  close() {
    this.closed = true
  }

  /** 麦克风来了 n 帧（每帧 20 毫秒），音量是 level。 */
  mic(level: number, n = 1) {
    for (let i = 0; i < n; i++) {
      this.time += 20
      this.onFrame?.(new Int16Array(480).fill(level), this.time)
    }
  }
}

export class FakeSocket implements SocketLike {
  binaryType = ''
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((event: { data: unknown }) => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null
  sent: unknown[] = []

  send(data: unknown) {
    this.sent.push(typeof data === 'string' ? JSON.parse(data) : data)
  }
  close() {
    if (this.readyState === 3) return
    this.readyState = 3
    this.onclose?.({ code: 1000 })
  }

  open() {
    this.readyState = 1
    this.onopen?.()
  }
  /** 后端发来一条 JSON 消息。 */
  recv(message: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(message) })
  }
  /** 后端发来一块音频。 */
  audio(bytes = 4800) {
    this.onmessage?.({ data: new ArrayBuffer(bytes) })
  }
  /** 连接断了。 */
  drop(code = 1006) {
    this.readyState = 3
    this.onclose?.({ code })
  }
  json(type: string) {
    return this.sent.filter(
      (m): m is Record<string, unknown> => !ArrayBuffer.isView(m) && (m as { type?: string }).type === type,
    )
  }
  get frames() {
    return this.sent.filter((m) => ArrayBuffer.isView(m)).length
  }
}

export const READY = {
  type: 'ready',
  status: 'ready',
  mode: 'simulation',
  language: 'zh',
  resumed: false,
  awaiting: null,
  vad: { loud_rms: 400, onset_frames: 3, barge_loud_rms: 800, barge_onset_frames: 5, noise_factor: 2.5 },
}
