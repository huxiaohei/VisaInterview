"""模拟面签的语音通道（工作包 K5b）。

管线：浏览器采音 → WebSocket → 判定说完 → 流式识别 → 对话控制层（service.decide）
→ 逐句流式合成 → 浏览器播放。
说什么、要不要追问、要不要打断，全部由控制层决定；这里只负责听和说。

- session.py   管线本体（一条 WebSocket 连接一个 VoiceSession）
- endpoint.py  开口 / 说完的判定
- asr.py       流式识别客户端
- tts.py       流式合成客户端
- recording.py 整场录音
- registry.py  断线期间保留的场次状态
- router.py    WebSocket 和 HTTP 接口
"""
