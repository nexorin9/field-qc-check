"""FastAPI 应用实例 + 全局错误处理。

设计要点
========

- ``create_app(runs_dir=None)`` 工厂：测试可注入临时 ``runs_dir``，生产用
  环境变量 ``FIELD_QC_LEDGER_DIR`` 或默认 ``./runs``；
- 全局异常 → 结构化 ``{ok: false, error: {message, code}}``；
- 路由在 ``routes.py`` 里以 ``APIRouter`` 实现，本模块仅挂载；
- Web 看板（残差表 + 优先级筛选 + 复核勾选）以 Jinja2 模板渲染，htmx
  做局部刷新；
- CORS 关（本轮不鉴权 + 占位说明）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Union

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from field_qc_check.web.routes_runs import router as runs_router
from field_qc_check.web.routes_solve import router as solve_router
from field_qc_check.web.web_routes import router as web_router


# Web 模板与静态资源目录（相对本文件）
WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


# 默认 ledger 目录（可被环境变量覆盖）
DEFAULT_RUNS_DIRNAME = "runs"
ENVVAR_LEDGER_DIR = "FIELD_QC_LEDGER_DIR"


def _resolve_runs_dir(runs_dir: Optional[Union[str, Path]]) -> Path:
    """解析 runs 目录：参数 > 环境变量 > 默认 ./runs。"""

    if runs_dir is not None:
        return Path(runs_dir)
    env_val = os.environ.get(ENVVAR_LEDGER_DIR)
    if env_val:
        return Path(env_val)
    return Path(DEFAULT_RUNS_DIRNAME)


def create_app(runs_dir: Optional[Union[str, Path]] = None) -> FastAPI:
    """工厂函数：构建 FastAPI 实例并挂载路由。"""

    resolved_runs_dir = _resolve_runs_dir(runs_dir)
    app = FastAPI(
        title="质控现场指标核对系统 HTTP API",
        version="0.1.0",
        description=(
            "上传指标 Excel + 制度红线 JSON → 求解 → 残差表 + 整改优先级。"
            "本轮不鉴权，仅供内网 / 测试使用。"
        ),
    )
    # 把解析后的 runs_dir 存到 app.state，供 routes 读取
    app.state.runs_dir = resolved_runs_dir
    # 启动时确保目录存在
    resolved_runs_dir.mkdir(parents=True, exist_ok=True)

    # 模板引擎（看板用）
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    app.state.templates = templates

    # 静态资源（CSS / 自托管 htmx）；若目录不存在则跳过挂载
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.exception_handler(ValueError)
    async def _value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
        """业务校验失败（非法 run_id / Excel 缺列 等）。"""

        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "data": None,
                "error": {"message": str(exc), "code": "bad_request"},
            },
        )

    @app.exception_handler(FileNotFoundError)
    async def _not_found_handler(request: Request, exc: FileNotFoundError) -> JSONResponse:
        """run_id 不存在 / 文件丢失。"""

        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "data": None,
                "error": {"message": str(exc), "code": "not_found"},
            },
        )

    @app.exception_handler(FileExistsError)
    async def _conflict_handler(request: Request, exc: FileExistsError) -> JSONResponse:
        """重复创建 run / 冲突。"""

        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "data": None,
                "error": {"message": str(exc), "code": "conflict"},
            },
        )

    @app.get("/health", tags=["meta"])
    async def health() -> dict:
        """存活探针。"""

        return {"ok": True, "data": {"status": "up"}, "error": None}

    app.include_router(solve_router, prefix="/api/v1", tags=["qc"])
    app.include_router(runs_router, prefix="/api/v1", tags=["qc"])
    app.include_router(web_router, tags=["dashboard"])
    return app


# 模块级默认实例（供 ``uvicorn field_qc_check.web.app:app`` 直接使用）
app = create_app()
