"""材料预检（PRD 6.3）：把事实底稿、材料原文、检查规则、资料库条目交给模型，
模型直接写出 Markdown 报告，同时返回一小段结构化的问题清单。

- rules.md          检查规则清单。改规则就是改这个文件，下次预检生效。
- system_prompt.md  报告的写法和底线。
- prompt.py         把一个个案的资料拼成提示词（评测也用它）。
- jobs.py           后台任务 precheck.run。
- service.py        给其他模块用的读取函数：get_followup_points（追问点）。
"""
