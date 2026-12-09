"""面签评估报告（PRD 6.6）：把一场仿真面试的转写、当时依据的事实底稿、公司口径和已核实的政策条目
交给模型，模型直接写出 Markdown 报告，同时返回一小段结构化的结论。训练模式不出报告。

- system_prompt.md  报告的写法和底线。
- prompt.py         把一场面试的资料拼成提示词（评测也用它）。
- render.py         报告开头、把问答原文插到每道题下面、结构化结论的整理。
- jobs.py           后台任务 evaluation.run。
- service.py        给其他模块用的入口：on_interview_finished（面试结束时调）、
                    ensure_evaluation、get_latest_evaluation（个案最近一次评估结论）。
"""
