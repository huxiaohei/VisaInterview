"""示范模块：上传文件 → 后台任务 → 调模型 → 存结果 → 页面显示。

后续功能模块照这个目录的写法做。这个模块接入时没有改 main.py、core/ 或前端 app/ 的任何文件：
- models.py  里的表被 app.modules.discover() 自动导入，迁移用 make migration 生成；
- router.py  里名为 router 的 APIRouter 被自动挂到 /api 下；
- jobs.py    里用 @job 登记的任务被 worker 自动加载。
"""
