"""HTTP / Web 交付面。

模块拆分
========

- ``app.py``：FastAPI 实例 + 路由挂载 + 错误处理；
- ``routes_solve.py``：``POST /api/v1/solve``（task 24 拆分）；
- ``routes_runs.py``：``GET /runs/{id}`` / ``POST /runs/{id}/confirm`` /
  ``GET /runs/{id}/export``（task 25 拆分）；
- ``routes.py``：兼容 shim，保留 ``router`` 空 APIRouter 供旧导入面；
- ``web_routes.py``：Jinja2 + htmx Web 看板（残差表 + 优先级筛选 + 复核勾选）。

响应统一包装 ``{ok, data, error}`` 便于 Web 看板 / 移动端解析。

参考来源（仅作模式证据，禁写 README）：
- ``scripts/make_docs.py`` 的"输入 → 主函数 → 输出"主路径；
- ``源仓库/partitioned_matrix_view_template.py`` 的工厂条件
  分发（policy_version 选制品）— 见 ``dsl.expand.build_factory_dispatch``。
"""

from __future__ import annotations

from field_qc_check.web.app import app, create_app

__all__ = ["app", "create_app"]
