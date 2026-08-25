"""HTTP routes — 已迁移到 ``routes_solve.py`` / ``routes_runs.py`` 拆分模块。

历史
====

- task 10：先在此模块实现 ``POST /solve`` + ``GET /runs/{id}`` +
  ``POST /runs/{id}/confirm`` + ``GET /runs/{id}/export`` 四端点；
- task 24：``/solve`` 迁移到 ``routes_solve.py``；
- task 25：``/runs/*`` 三端点迁移到 ``routes_runs.py``。

本模块
======

为保持 ``from field_qc_check.web.routes import router`` / ``api_router`` 等
旧导入面可用，保留 ``router`` 变量名（空 APIRouter）。app.py 已统一挂载
``solve_router`` + ``runs_router``，本 router 不再被 include，避免出现
重复端点。
"""

from __future__ import annotations

from fastapi import APIRouter


# 兼容旧导入面：保留 router 符号，但路由表为空（避免与 routes_solve /
# routes_runs 重复挂载同一路径）。
router = APIRouter()


__all__ = ["router"]
