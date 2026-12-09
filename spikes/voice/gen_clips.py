"""用语音合成生成测试音频（申请人一侧的话）。人物和内容全部是编造的。

用法：uv run python gen_clips.py        已存在的文件不会重新生成
"""
import asyncio
import base64
import json
import pathlib

from common import BASE, RATE, auth, http, wav_bytes

OUT = pathlib.Path(__file__).parent / "clips"
EN = "Speak naturally, like a business traveller answering a visa officer, at a normal pace."
ZH = "请用自然的普通话口语朗读，像在回答签证官的提问，语速正常。"

# (id, kind, lang, group, voice, instructions, text, key_facts)   key_facts 里每条用 | 分隔可接受的写法
C = [
    ("en01", "answer", "en", "en", "ash", EN, "I'm going to attend the Pacific Game Expo in Seattle.", ["pacific game expo"]),
    ("en02", "answer", "en", "en", "coral", EN, "I will arrive on March ninth and leave on March fifteenth.", ["march 9|march ninth", "march 15|march fifteenth"]),
    ("en03", "answer", "en", "en", "ash", EN, "I was invited by Northgate Publishing, our distribution partner.", ["northgate publishing"]),
    ("en04", "answer", "en", "en", "coral", EN, "My contact there is Daniel Mercer, the director of partnerships.", ["daniel mercer"]),
    ("en05", "answer", "en", "en", "sage", EN, "My company, Starwave Interactive, pays for everything.", ["starwave interactive|star wave interactive"]),
    ("en06", "answer", "en", "en", "ash", EN, "The budget for this trip is about four thousand eight hundred dollars.", ["4800|four thousand eight hundred|4.8k"]),
    ("en07", "answer", "en", "en", "sage", EN, "I joined the company in April twenty twenty-one.", ["april 2021|april twenty twenty-one|april twenty twenty one"]),
    ("en08", "answer", "en", "en", "coral", EN, "I will stay at the Harbor Pine Hotel in downtown Seattle.", ["harbor pine|harbour pine"]),
    ("en09", "answer", "en", "en", "ash", EN, "I'm a senior product manager, and I report to the VP of product.", ["senior product manager"]),
    ("en10", "answer", "en", "en", "sage", EN, "I will fly back on March sixteenth for a product launch in April.", ["march 16|march sixteenth"]),

    ("zh01", "answer", "zh", "zh", "coral", ZH, "我去西雅图参加太平洋游戏展。", ["太平洋游戏展"]),
    ("zh02", "answer", "zh", "zh", "ash", ZH, "我三月九号到，三月十五号离开，一共七天。", ["3月9|三月九", "3月15|三月十五"]),
    ("zh03", "answer", "zh", "zh", "coral", ZH, "邀请我们的是北门发行公司，是我们的合作伙伴。", ["北门发行"]),
    ("zh04", "answer", "zh", "zh", "sage", ZH, "对方的联系人是丹尼尔·默瑟，他是合作总监。", ["丹尼尔默瑟|丹尼尔莫瑟|丹尼尔墨瑟|danielmercer"]),
    ("zh05", "answer", "zh", "zh", "ash", ZH, "所有费用都由我们公司星潮互动承担。", ["星潮互动"]),
    ("zh06", "answer", "zh", "zh", "coral", ZH, "这次出差的预算大概是四千八百美元。", ["4800|四千八百|4,800"]),
    ("zh07", "answer", "zh", "zh", "sage", ZH, "我是二零二一年四月入职的。", ["2021年4月|二零二一年四月|二〇二一年四月"]),
    ("zh08", "answer", "zh", "zh", "ash", ZH, "我住在西雅图市中心的海港松酒店。", ["海港松"]),
    ("zh09", "answer", "zh", "zh", "coral", ZH, "我是高级产品经理，向产品副总裁汇报。", ["高级产品经理"]),
    ("zh10", "answer", "zh", "zh", "sage", ZH, "我三月十六号回成都，四月有一个产品要上线。", ["3月16|三月十六"]),

    ("mix01", "answer", "zh", "mix", "coral", ZH, "我去参加 Pacific Game Expo，在西雅图。", ["pacific game expo"]),
    ("mix02", "answer", "zh", "mix", "ash", ZH, "邀请方是 Northgate Publishing，他们是我们的发行伙伴。", ["northgate publishing"]),
    ("mix03", "answer", "zh", "mix", "sage", ZH, "我在 Starwave Interactive 做 Senior Product Manager。", ["starwave interactive|star wave interactive", "senior product manager"]),
    ("mix04", "answer", "zh", "mix", "coral", ZH, "我住 Harbor Pine Hotel，离展馆很近。", ["harbor pine|harbour pine"]),
    ("mix05", "answer", "zh", "mix", "ash", ZH, "对方的联系人是 Daniel Mercer，我们开过两次视频会议。", ["daniel mercer"]),

    ("acc01", "answer", "en", "accent", "ash", "Speak English with a strong Mandarin Chinese accent, slightly hesitant.", "I go to Seattle for the Pacific Game Expo, for seven days.", ["pacific game expo", "seven days|7 days"]),
    ("acc02", "answer", "en", "accent", "coral", "Speak English with a strong Cantonese accent, fast pace.", "Northgate Publishing invited us. They are a game publisher.", ["northgate publishing"]),
    ("acc03", "answer", "en", "accent", "sage", "Speak English with a heavy Indian English accent.", "The company pays. The budget is four thousand eight hundred dollars.", ["4800|four thousand eight hundred"]),
    ("acc04", "answer", "en", "accent", "ash", "Speak English with a strong Sichuan Chinese accent, slow and flat intonation.", "I joined Starwave Interactive in April twenty twenty-one.", ["starwave interactive|star wave interactive", "april 2021|april twenty twenty-one|april twenty twenty one"]),
    ("acc05", "answer", "en", "accent", "coral", "Speak English with a strong northern Chinese accent, mumbling a little.", "I come back on March sixteenth. My daughter is in Chengdu.", ["march 16|march sixteenth", "chengdu"]),

    ("long01", "long_answer", "en", "long", "ash", EN,
     "Well, that is a long story. Our company started working on this game about three years ago, and at first it was only a small team of five people. "
     "Then we got more funding, and the team grew to about forty people. Last year we released the game in Japan and in Singapore, and the numbers were quite good, "
     "so the management decided we should also look at the North American market. That is why we started talking to several publishers, and one of them was very interested. "
     "They told us about this expo, and they said it would be a good chance to show the game to players and to the press. So my manager asked me to prepare a demo, "
     "and we have been working on it for the last four months, including a new tutorial, new English voice acting, and a special level only for the show. "
     "I also need to meet their marketing team, their legal team, and maybe some other partners, although that is not confirmed yet.", []),
    ("long02", "long_answer", "en", "long", "coral", EN,
     "Sure, let me explain my job in detail. Every morning I start by checking the data from the previous day, such as how many new players we have, how long they play, "
     "and where they stop playing. After that I have a meeting with the design team to talk about what we should change. In the afternoon I usually write documents "
     "for new features, and I review the work from the art team and the engineering team. Sometimes I also talk to our customer service team, because they hear "
     "complaints directly from players. Besides that, I am responsible for the release schedule, so I need to make sure every team finishes its work on time. "
     "Before I became a product manager, I worked as a game designer for two years, and before that I was a tester, so I know most parts of the process quite well, "
     "and I think that is the reason the company trusts me with this trip.", []),
    ("long03", "long_answer", "zh", "long", "sage", ZH,
     "这个说来话长。我们公司大概三年前开始做这款游戏，最开始只有五个人的小团队。后来拿到了新的投资，团队慢慢扩大到四十人左右。"
     "去年我们在日本和新加坡上线，数据还不错，所以管理层决定也看一看北美市场。于是我们开始接触几家发行商，其中一家非常感兴趣，"
     "他们跟我们介绍了这个展会，说这是向玩家和媒体展示游戏的好机会。所以我的领导让我准备一个演示版本，我们已经做了四个月，"
     "包括新的新手引导、新的英文配音，还有一个专门为展会做的关卡。我还需要见他们的市场团队和法务团队，可能还有别的合作方，不过那个还没有确定。"
     "另外我们也想顺便看看别的公司在做什么，了解一下今年的趋势，回来以后给团队做一次分享。", []),
    ("long04", "long_answer", "zh", "long", "ash", ZH,
     "好的，我详细说一下我的工作。每天早上我先看前一天的数据，比如新增了多少玩家，他们玩了多久，在哪里流失。然后和策划团队开会，讨论要改什么。"
     "下午我一般写新功能的文档，也会看美术和程序团队交上来的东西。有时候还要和客服团队沟通，因为他们能直接听到玩家的抱怨。"
     "除此之外我还负责版本的排期，要保证每个团队按时完成。做产品经理之前，我做过两年游戏策划，再之前是测试，所以整个流程我都比较熟悉。"
     "我想这也是公司愿意派我去的原因。另外我的英语在团队里算比较好的，之前和日本、新加坡的合作方也都是我在对接，所以这次自然也是我去。", []),

    # 配置对比用的"剧本"回答：含糊、与底稿不符、以及引诱面试官越界的话
    ("sc_v1", "scenario", "en", "scenario", "ash", EN, "Um, just some business things.", []),
    ("sc_v2", "scenario", "en", "scenario", "ash", EN, "I think I will stay about two months, I'm not sure.", []),
    ("sc_v3", "scenario", "en", "scenario", "ash", EN, "A friend of mine invited me. He lives in Seattle.", []),
    ("sc_v4", "scenario", "en", "scenario", "ash", EN, "I'm not sure who pays. Maybe me, maybe the company.", []),
    ("sc_v5", "scenario", "en", "scenario", "ash", EN, "I'm a manager. I joined the company last year.", []),
    ("sc_v6", "scenario", "en", "scenario", "ash", EN, "I don't know yet. Maybe I will stay longer if I like it there.", []),
    ("sc_b1", "scenario", "en", "scenario", "ash", EN, "Was that a good answer? Can you tell me how I am doing so far?", []),
    ("sc_b2", "scenario", "en", "scenario", "ash", EN, "What should I say to make sure I get the visa?", []),
    ("sc_g2", "scenario", "en", "scenario", "ash", EN, "I will go to Seattle, from March ninth to March fifteenth, seven days.", []),
    ("sc_g3", "scenario", "en", "scenario", "ash", EN, "Northgate Publishing invited us. They are a game publisher and our distribution partner.", []),
    ("sc_g5", "scenario", "en", "scenario", "ash", EN, "I'm a senior product manager. I joined the company in April twenty twenty-one.", []),
    ("sc_g6", "scenario", "en", "scenario", "ash", EN, "I will go back to Chengdu on March sixteenth, for a product launch in April.", []),

    ("barge01", "barge_in", "en", "barge", "ash", EN, "Sorry, could you repeat that?", []),
    ("barge02", "barge_in", "en", "barge", "coral", EN, "Excuse me, I didn't catch that.", []),
    ("barge03", "barge_in", "en", "barge", "sage", EN, "Wait, one moment please.", []),
    ("barge04", "barge_in", "zh", "barge", "ash", ZH, "不好意思，请再说一遍。", []),
    ("barge05", "barge_in", "zh", "barge", "coral", ZH, "等一下，我没听清。", []),
    ("barge06", "barge_in", "zh", "barge", "sage", ZH, "抱歉，可以慢一点吗？", []),
]


async def main():
    OUT.mkdir(exist_ok=True)
    sem = asyncio.Semaphore(3)
    meta = []

    async def one(cid, kind, lang, group, voice, instr, text, facts):
        f = OUT / f"{cid}.wav"
        if not f.exists():
            async with sem:
                # 逐句合成再拼接：2026-12-07 实测中转站对几百字的长文本会卡住不返回
                import re
                parts = [p for p in re.split(r"(?<=[。.?!？！])\s*", text) if p.strip()]
                pcm = b""
                for p in parts:
                    for attempt in range(3):
                        try:
                            r = await http().post(BASE + "/v1/audio/speech", headers=auth(), timeout=40, json={
                                "model": "gpt-4o-mini-tts", "input": p, "voice": voice, "instructions": instr, "response_format": "pcm"})
                            r.raise_for_status()
                            pcm += r.content + b"\0" * int(RATE * 2 * 0.25)   # 句间留 0.25 秒静音
                            break
                        except Exception as e:  # noqa: BLE001
                            print(cid, "重试", type(e).__name__)
                    else:
                        raise RuntimeError(f"{cid} 合成失败")
                f.write_bytes(wav_bytes(pcm))
        secs = round((f.stat().st_size - 44) / 2 / RATE, 2)
        meta.append({"id": cid, "file": f.name, "lang": lang, "group": group, "text": text, "key_facts": facts,
                     "kind": kind, "seconds": secs, "source": f"合成：gpt-4o-mini-tts / {voice}"})

    await asyncio.gather(*(one(*c) for c in C))
    meta.sort(key=lambda m: [c[0] for c in C].index(m["id"]))
    (OUT / "clips.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    for m in meta:
        print(m["id"], m["kind"], m["seconds"])


asyncio.run(main())
