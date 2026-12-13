import { expect, test } from 'vitest'
import { NoiseFloor, rms, SpeechGate } from '../vad'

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

test('背景噪声取最近几秒里最安静的那一档，攒够一秒才开始估计', () => {
  const floor = new NoiseFloor()
  for (let i = 0; i < 49; i++) floor.feed(1000)
  expect(floor.level).toBe(0)
  floor.feed(1000)
  expect(floor.level).toBe(1000)
  for (let i = 0; i < 20; i++) floor.feed(9000) // 说话的响声不会把它拉上去
  expect(floor.level).toBe(1000)
  for (let i = 0; i < 300; i++) floor.feed(0)
  expect(floor.level).toBe(0)
})

test('打断门槛可以按帧给', () => {
  const gate = new SpeechGate(800, 2)
  expect(gate.feed(1000, 0, 2000)).toBeNull()
  expect(gate.feed(1000, 20, 2000)).toBeNull()
  expect(gate.feed(3000, 40, 2000)).toBeNull()
  expect(gate.feed(3000, 60, 2000)).toBe(40)
})
