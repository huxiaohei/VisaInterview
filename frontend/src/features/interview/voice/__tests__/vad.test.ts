import { expect, test } from 'vitest'
import { rms, SpeechGate } from '../vad'

test('音量是采样的均方根', () => {
  expect(rms(new Int16Array(0))).toBe(0)
  expect(rms(new Int16Array(480).fill(1000))).toBe(1000)
  expect(rms(Int16Array.from([3000, -3000]))).toBe(3000)
})

test('连续几帧够响才算开口，返回这串响声的开始时间', () => {
  const gate = new SpeechGate(800, 3)
  expect(gate.feed(900, 100)).toBeNull()
  expect(gate.feed(900, 120)).toBeNull()
  expect(gate.feed(900, 140)).toBe(100)
  expect(gate.feed(900, 160)).toBeNull() // 已经报过了，不重复报
})

test('中间有一帧不响就重新数', () => {
  const gate = new SpeechGate(800, 3)
  gate.feed(900, 100)
  gate.feed(900, 120)
  expect(gate.feed(100, 140)).toBeNull()
  gate.feed(900, 160)
  gate.feed(900, 180)
  expect(gate.feed(900, 200)).toBe(160)
})
