/** 音量和"开口了"的判断。和后端 voice/audio.py、endpoint.py 的口径一致（16 位采样的均方根）。 */

export function rms(frame: Int16Array): number {
  if (frame.length === 0) return 0
  let sum = 0
  for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i]
  return Math.sqrt(sum / frame.length)
}

/** 连续 onsetFrames 帧够响才算开口；中间有一帧不响就重新数。 */
export class SpeechGate {
  private run = 0
  private runStartedAt = 0
  private loudRms: number
  private onsetFrames: number

  constructor(loudRms: number, onsetFrames: number) {
    this.loudRms = loudRms
    this.onsetFrames = onsetFrames
  }

  /** 喂一帧。返回这一串响声是从什么时候开始的（刚好数够的那一帧返回，其余返回 null）。 */
  feed(level: number, at: number): number | null {
    if (level < this.loudRms) {
      this.run = 0
      return null
    }
    if (this.run === 0) this.runStartedAt = at
    this.run += 1
    return this.run === this.onsetFrames ? this.runStartedAt : null
  }

  reset(): void {
    this.run = 0
  }
}
