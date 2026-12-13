import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { VoiceClient, voiceUrl, type VoiceView } from '../client'
import { FakeEngine, FakeSocket, READY } from './fakes'

function setup() {
  const engine = new FakeEngine()
  const sockets: FakeSocket[] = []
  const views: VoiceView[] = []
  let wall = 1_000_000
  const client = new VoiceClient(
    engine,
    () => {
      sockets.push(new FakeSocket())
      return sockets[sockets.length - 1]
    },
    (view) => views.push(view),
    () => wall,
  )
  sockets[0].open()
  return {
    engine,
    sockets,
    client,
    get socket() {
      return sockets[sockets.length - 1]
    },
    get view() {
      return client.current
    },
    tick(ms: number) {
      wall += ms
      vi.advanceTimersByTime(ms)
    },
  }
}

/** 连上，面试官说完第一问，开始听。 */
function started(ready: Record<string, unknown> = READY) {
  const rig = setup()
  rig.socket.recv(ready)
  rig.socket.recv({ type: 'audio_start', rid: 1, speaker: 'interviewer', no_barge: false })
  rig.socket.audio()
  rig.socket.recv({ type: 'audio_end', rid: 1 })
  rig.engine.onPlaybackStart?.(1, rig.engine.time)
  rig.engine.onPlaybackEnd?.(1)
  return rig
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

test('连上后面试官开口：音频交给引擎播放，播完转入聆听', () => {
  const rig = setup()
  expect(rig.view.phase).toBe('connecting')
  rig.socket.recv(READY)
  expect(rig.view).toMatchObject({ phase: 'thinking', mode: 'simulation', language: 'zh' })

  rig.socket.recv({ type: 'audio_start', rid: 1, speaker: 'interviewer', no_barge: false })
  rig.socket.audio(4800)
  rig.socket.audio(2400)
  rig.socket.recv({ type: 'audio_end', rid: 1 })
  expect(rig.view.phase).toBe('speaking')
  expect(rig.engine.played).toEqual([
    { rid: 1, bytes: 4800 },
    { rid: 1, bytes: 2400 },
  ])
  expect(rig.engine.finished).toEqual([1])

  rig.engine.onPlaybackStart?.(1, 50)
  expect(rig.socket.json('playback_start')).toEqual([{ type: 'playback_start', rid: 1 }])
  rig.engine.onPlaybackEnd?.(1)
  expect(rig.socket.json('playback_end')).toEqual([{ type: 'playback_end', rid: 1 }])
  expect(rig.view.phase).toBe('listening')
})

test('播放断档记进事件流水', () => {
  const rig = started()
  rig.engine.onUnderrun?.(1, 180)
  expect(rig.client.log.at(-1)).toMatchObject({ ev: 'underrun', rid: 1, gap_ms: 180 })
})

test('麦克风的每一帧都送给后端，没人说话时也送', () => {
  const rig = started()
  rig.engine.mic(0, 10)
  rig.engine.mic(2000, 5)
  expect(rig.socket.frames).toBe(15)
})

test('响应延迟：申请人最后一次出声到回应开始播放', () => {
  const rig = started()
  rig.engine.mic(2000, 10) // 最后一帧响声在 200 毫秒
  rig.engine.mic(0, 25)
  rig.socket.recv({ type: 'state', value: 'thinking' })
  expect(rig.view.phase).toBe('thinking')
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  rig.socket.audio()
  rig.engine.onPlaybackStart?.(2, 2700)
  expect(rig.socket.json('playback_start').at(-1)).toEqual({ type: 'playback_start', rid: 2, n1_ms: 2500 })
})

test('申请人打断面试官：本地立刻停播，再通知后端，之后还在路上的音频不播', () => {
  const rig = started()
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  rig.socket.audio()
  const clears = rig.engine.clears

  rig.engine.mic(2000, 4)
  expect(rig.engine.clears).toBe(clears) // 四帧还不算
  rig.engine.mic(2000, 1)
  expect(rig.engine.clears).toBe(clears + 1)
  expect(rig.socket.json('barge')).toEqual([{ type: 'barge', rid: 2, stop_ms: 80 }])
  expect(rig.view.phase).toBe('listening')

  const played = rig.engine.played.length
  rig.socket.audio()
  rig.socket.recv({ type: 'audio_end', rid: 2 })
  expect(rig.engine.played.length).toBe(played)
  expect(rig.engine.finished).not.toContain(2)
})

test('不够响的声音（回声、杂音）不算打断', () => {
  const rig = started()
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  rig.engine.mic(600, 20)
  expect(rig.socket.json('barge')).toEqual([])
  expect(rig.view.phase).toBe('speaking')
})

test('不许打断的话（面试官打断申请人、结束语）不会被打断', () => {
  const rig = started()
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: true })
  rig.engine.mic(3000, 20)
  expect(rig.socket.json('barge')).toEqual([])
})

test('后端说停（按了按钮）就清掉正在播的', () => {
  const rig = started()
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  const clears = rig.engine.clears
  rig.socket.recv({ type: 'clear' })
  expect(rig.engine.clears).toBe(clears + 1)
})

test('仿真模式也有字幕：面试官的话、正在说的部分文字、最后听到的话', () => {
  const rig = setup()
  rig.socket.recv(READY)
  rig.socket.recv({ type: 'audio_start', rid: 1, speaker: 'interviewer', no_barge: false, text: '你去美国做什么？' })
  expect(rig.view.question).toBe('你去美国做什么？')
  rig.socket.recv({ type: 'partial', text: '去开' })
  expect(rig.view).toMatchObject({ partial: '去开', heard: '' })
  rig.socket.recv({ type: 'heard', text: '去开会。' })
  expect(rig.view).toMatchObject({ partial: '', heard: '去开会。' })
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false, text: '开什么会？' })
  expect(rig.view).toMatchObject({ question: '开什么会？', heard: '', partial: '' })
})

test('点"我说完了"告诉后端', () => {
  const rig = started()
  rig.client.done()
  expect(rig.socket.json('done')).toEqual([{ type: 'done' }])
})

test('周围一直吵：提示点"我说完了"，打断的门槛也跟着抬高', () => {
  const rig = started({ ...READY, vad: { ...READY.vad, noise_factor: 2.5 } })
  expect(rig.view.noisy).toBe(false)
  rig.engine.mic(1000, 300) // 6 秒持续的噪声：比开口门槛 400 响
  expect(rig.view.noisy).toBe(true)
  // 面试官说话时，同样响的噪声不再算打断
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  rig.socket.audio()
  rig.engine.mic(1000, 20)
  expect(rig.socket.json('barge')).toEqual([])
  rig.engine.mic(6000, 10) // 真开口了
  expect(rig.socket.json('barge')).toHaveLength(1)
  rig.engine.mic(0, 300) // 安静下来
  expect(rig.view.noisy).toBe(false)
})

test('训练模式：显示面试官的话、听到的回答和点评', () => {
  const rig = setup()
  rig.socket.recv({ ...READY, mode: 'training' })
  rig.socket.recv({
    type: 'audio_start',
    rid: 1,
    speaker: 'interviewer',
    no_barge: false,
    text: '你这次去美国做什么？',
    awaiting: 'answer',
  })
  expect(rig.view).toMatchObject({ question: '你这次去美国做什么？', awaiting: 'answer' })
  rig.socket.recv({ type: 'state', value: 'thinking' })
  rig.socket.recv({ type: 'heard', text: '去开会。' })
  rig.socket.recv({ type: 'coach', kind: 'feedback', text: '回答太短。', awaiting: 'review' })
  expect(rig.view).toMatchObject({
    phase: 'listening',
    heard: '去开会。',
    coach: { kind: 'feedback', text: '回答太短。' },
    awaiting: 'review',
  })
  rig.client.command('retry')
  expect(rig.socket.json('command')).toEqual([{ type: 'command', name: 'retry' }])
})

test('按钮现在不能用：显示后端的中文提示，面试照常', () => {
  const rig = started()
  rig.socket.recv({ type: 'error', code: 'error', message: '现在不能重答。' })
  expect(rig.view).toMatchObject({ phase: 'listening', notice: '现在不能重答。', error: '' })
})

test('面试结束：记下结论和录音，不再重连', () => {
  const rig = started()
  rig.socket.recv({ type: 'ended', status: 'finished', verdict: 'pass', recording_file_id: 'f1' })
  expect(rig.view).toMatchObject({
    phase: 'ended',
    ended: { status: 'finished', verdict: 'pass', recordingFileId: 'f1' },
  })
  rig.tick(10_000)
  expect(rig.sockets.length).toBe(1)
})

test('断线后自动重连，连上后接着来', () => {
  const rig = started()
  rig.socket.recv({ type: 'audio_start', rid: 2, speaker: 'interviewer', no_barge: false })
  const clears = rig.engine.clears
  rig.socket.drop()
  expect(rig.view.phase).toBe('reconnecting')
  expect(rig.engine.clears).toBe(clears + 1)
  rig.engine.mic(2000, 3) // 断着的时候麦克风的音频丢掉，不报错

  rig.tick(500)
  expect(rig.sockets.length).toBe(2)
  rig.socket.open()
  rig.socket.recv({ ...READY, status: 'in_progress', resumed: true })
  expect(rig.view.phase).toBe('thinking')
  rig.socket.recv({ type: 'audio_start', rid: 1, speaker: 'interviewer', no_barge: false })
  rig.socket.audio()
  expect(rig.engine.played.at(-1)).toEqual({ rid: 1, bytes: 4800 })
})

test('一直连不上：两分钟后放弃，给出中文说明', () => {
  const rig = started()
  rig.socket.drop()
  for (let i = 0; i < 40 && rig.view.phase !== 'failed'; i++) {
    rig.tick(5000)
    rig.socket.drop()
  }
  expect(rig.view.phase).toBe('failed')
  expect(rig.view.error).toMatch(/重连/)
})

test('后端报错后随即关闭连接：不重连，显示原因', () => {
  const rig = setup()
  rig.socket.recv({ type: 'error', code: 'not_configured', message: '语音服务还没有配置。' })
  rig.socket.drop(1000)
  expect(rig.view).toMatchObject({ phase: 'failed', error: '语音服务还没有配置。' })
  rig.tick(10_000)
  expect(rig.sockets.length).toBe(1)
})

test('这场面试在别的窗口打开了：不重连', () => {
  const rig = started()
  rig.socket.drop(4001)
  expect(rig.view.phase).toBe('replaced')
  rig.tick(10_000)
  expect(rig.sockets.length).toBe(1)
})

test('离开页面：断开，不再重连', () => {
  const rig = started()
  rig.client.dispose()
  rig.tick(10_000)
  expect(rig.sockets.length).toBe(1)
  expect(rig.socket.readyState).toBe(3)
})

test('语音通道的地址跟着页面走', () => {
  const at = (href: string) => voiceUrl('s1', new URL(href) as unknown as Location)
  expect(at('https://visa.example/cases/c1/interview')).toBe(
    'wss://visa.example/api/interview/sessions/s1/voice',
  )
  expect(at('http://localhost:5173/cases/c1/interview')).toBe(
    'ws://localhost:5173/api/interview/sessions/s1/voice',
  )
})
