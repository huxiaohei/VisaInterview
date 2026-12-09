"""创建应用。各模块的路由由 app.modules 自动发现，这里不需要逐个登记。"""

from fastapi import FastAPI

from app.core.errors import install_error_handlers
from app.modules import routers


def create_app() -> FastAPI:
    app = FastAPI(title="VisaInterview", docs_url="/api/docs", openapi_url="/api/openapi.json")
    install_error_handlers(app)

    @app.get("/api/health", tags=["core"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    for router in routers():
        app.include_router(router, prefix="/api")
    return app
