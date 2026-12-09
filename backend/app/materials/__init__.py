"""材料：上传后自动归类、抽取字段，逐项确认或修正，替换时保留旧版本。

材料表 materials 在 app.core.domain_models 里。抽取状态、字段、原文等都存在它的 extracted 列
（JSONB），结构见 app.materials.service 开头的说明。
"""
