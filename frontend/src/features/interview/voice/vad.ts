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

  /** 喂一帧。返回这一串响声是从什么时候开始的（刚好数够的那一帧返回，其余返回 null）。
   * threshold 是这一帧用的门槛（嘈杂时会抬高），不给就用构造时的。 */
  feed(level: number, at: number, threshold: number = this.loudRms): number | null {
    if (level < threshold) {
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

const NOISE_WINDOW = 250 // 看最近 5 秒
const NOISE_MIN_FRAMES = 50 // 攒够 1 秒才开始估计
const NOISE_QUANTILE = 0.05

/** 背景噪声：最近几秒里最安静的那 5% 的音量。和后端 endpoint.py 的估计方法一致。
 * 说话时字和字之间也有空隙，所以取到的仍是背景，不会被说话声拉上去。 */
export class NoiseFloor {
  level = 0
  private levels: number[] = []

  feed(level: number): void {
    this.levels.push(level)
    if (this.levels.length > NOISE_WINDOW) this.levels.shift()
    if (this.levels.length < NOISE_MIN_FRAMES) return
    const ordered = [...this.levels].sort((a, b) => a - b)
    this.level = ordered[Math.floor(ordered.length * NOISE_QUANTILE)]
  }
}
