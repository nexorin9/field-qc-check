"""HTTP /solve 端点测试 — 专注于 ``POST /api/v1/solve`` 的 multipart 上传与结构化响应。

要点
====

- ``routes_solve.py`` 是 task 24 拆分出的独立模块，仅承载 ``/solve`` 端点；
- 用 ``create_app(runs_dir=tmp_path / 'runs')`` 注入临时 ledger；
- ``TestClient`` 模拟 multipart 上传，避免依赖真实文件 IO；
- 验证信封 ``{ok, data, error}``、字段完整性、异常路径。

不覆盖
======

- ``/runs/{id}`` / ``/runs/{id}/confirm`` / ``/runs/{id}/export``：由
  ``test_api.py`` / task 25 拆出的 ``test_api_runs.py`` 验证；
- 完整状态推进链路：见 ``test_api.py::TestEndToEnd``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


# 项目根
PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"


# ---------- fixture ----------
@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """注入临时 runs_dir 的 FastAPI TestClient。"""

    from field_qc_check.web.app import create_app

    runs_dir = tmp_path / "runs"
    app = create_app(runs_dir=runs_dir)
    return TestClient(app)


@pytest.fixture
def indicators_bytes() -> bytes:
    """读取 fixture indicators.xlsx → bytes。"""

    p = FIXTURES_DIR / "indicators.xlsx"
    return p.read_bytes()


@pytest.fixture
def policy_bytes() -> bytes:
    """读取 fixture policy.json → bytes。"""

    p = FIXTURES_DIR / "policy.json"
    return p.read_text(encoding="utf-8").encode("utf-8")


def _envelope(resp) -> dict[str, Any]:
    """TestClient Response → 解包到标准 ``{ok, data, error}`` 信封。

    FastAPI ``HTTPException(detail={...})`` → 响应体 ``{"detail": {...}}``；
    此处把 ``detail`` 字段拉平到顶层，便于断言。
    """

    body = resp.json()
    if isinstance(body, dict) and "detail" in body and "ok" not in body:
        detail = body["detail"]
        if isinstance(detail, dict) and ("ok" in detail or "error" in detail or "data" in detail):
            return detail
    return body


# ---------- POST /solve ----------
class TestSolveRoute:
    """``routes_solve.py`` 的端到端断言。"""

    def test_solve_happy_path_returns_envelope(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """合法 Excel + policy → 200 + 信封完整 + run_id 32 位 + 摘要。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "solve-tester", "baseline_window": "6"},
        )
        assert resp.status_code == 200, resp.text
        body = _envelope(resp)
        assert body["ok"] is True
        assert body["error"] is None
        data = body["data"]
        assert isinstance(data, dict)

        # run_id 必填且为 32 位 hex
        assert isinstance(data["run_id"], str)
        assert len(data["run_id"]) == 32
        # problem_hash 必填
        assert isinstance(data["problem_hash"], str)
        assert len(data["problem_hash"]) == 64
        # policy_version / source / reviewer 必填
        assert data["policy_version"] == "v1.0"
        assert isinstance(data["source"], str) and data["source"]
        assert data["reviewer"] == "solve-tester"
        # residual_count > 0
        assert data["residual_count"] > 0
        # summary 含 high / med / low 三档
        assert "high" in data["summary"]
        assert "med" in data["summary"]
        assert "low" in data["summary"]
        # solver_meta 状态字段合法
        assert data["solver_meta"]["status"] in (0, 1, 2, 3, 4)
        assert "nfev" in data["solver_meta"]
        assert "infeasible_bounds" in data["solver_meta"]

    def test_solve_default_reviewer_falls_back(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """未传 reviewer + 非 TTY → 回退到 ``demo``。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
        )
        assert resp.status_code == 200, resp.text
        data = _envelope(resp)["data"]
        assert data["reviewer"] == "demo"

    def test_solve_baseline_window_too_large(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """baseline_window 越界（> 24）→ 400 + bad_window。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "x", "baseline_window": "30"},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["ok"] is False
        assert body["error"]["code"] == "bad_window"

    def test_solve_baseline_window_too_small(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """baseline_window < 1 → 400 + bad_window。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "x", "baseline_window": "0"},
        )
        assert resp.status_code == 400
        assert _envelope(resp)["error"]["code"] == "bad_window"

    def test_solve_invalid_excel_returns_400(
        self, client: TestClient, policy_bytes: bytes
    ) -> None:
        """非法 Excel（乱码）→ 400 + bad_excel。"""

        bad = b"not an excel file at all"
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    bad,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "x"},
        )
        # 400（解析失败）或 422（multipart 校验失败）都允许；优先 400 + bad_excel
        assert resp.status_code in (400, 422), resp.text
        if resp.status_code == 400:
            assert _envelope(resp)["error"]["code"] == "bad_excel"

    def test_solve_invalid_policy_returns_400(
        self, client: TestClient, indicators_bytes: bytes
    ) -> None:
        """非法 policy JSON → 400 + bad_policy。"""

        bad = b"{not valid json"
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", bad, "application/json"),
            },
            data={"reviewer": "x"},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["error"]["code"] == "bad_policy"

    def test_solve_missing_indicators_returns_422(
        self, client: TestClient, policy_bytes: bytes
    ) -> None:
        """缺 indicators 上传字段 → 422（FastAPI multipart 校验）。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "x"},
        )
        assert resp.status_code == 422

    def test_solve_missing_policy_returns_422(
        self, client: TestClient, indicators_bytes: bytes
    ) -> None:
        """缺 policy 上传字段 → 422（FastAPI multipart 校验）。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            },
            data={"reviewer": "x"},
        )
        assert resp.status_code == 422

    def test_solve_idempotent_by_problem_hash(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """同一 (indicators, policy, reviewer) 两次 solve → 同一 problem_hash。

        spec §4 幂等并发重试维度：同一 problem_hash 重放结果一致。
        注意：本工具不主动 dedup（同 problem_hash 落两条 run）；此处仅验证
        ``problem_hash`` 稳定可复算。
        """

        kwargs = {
            "files": {
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            "data": {"reviewer": "idempotent"},
        }
        r1 = client.post("/api/v1/solve", **kwargs)
        r2 = client.post("/api/v1/solve", **kwargs)
        assert r1.status_code == 200
        assert r2.status_code == 200
        d1 = _envelope(r1)["data"]
        d2 = _envelope(r2)["data"]
        # problem_hash 应当一致
        assert d1["problem_hash"] == d2["problem_hash"]
        # residual_count 应当一致
        assert d1["residual_count"] == d2["residual_count"]
        # summary 应当一致
        assert d1["summary"] == d2["summary"]

    def test_solve_writes_ledger_file(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes, tmp_path: Path
    ) -> None:
        """solve 成功应在 runs_dir 下落盘一份 ``runs/<run_id>.json``。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": (
                    "indicators.xlsx",
                    indicators_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "ledger-checker"},
        )
        assert resp.status_code == 200
        run_id = _envelope(resp)["data"]["run_id"]

        # ledger 文件应当存在
        runs_dir = tmp_path / "runs"
        ledger_files = list(runs_dir.glob(f"{run_id}.json"))
        assert len(ledger_files) == 1
        # 文件大小 > 0
        assert ledger_files[0].stat().st_size > 0


# ---------- 路由模块级断言 ----------
class TestSolveModuleImports:
    """``routes_solve`` 模块结构与导入隔离。"""

    def test_routes_solve_module_isolated(self) -> None:
        """``routes_solve`` 模块独立、可单独导入。"""

        from field_qc_check.web import routes_solve

        assert routes_solve.router is not None
        # 路由表只含 /solve，不含其他路径
        paths = [r.path for r in routes_solve.router.routes]
        assert paths == ["/solve"]

    def test_routes_module_no_longer_defines_solve(self) -> None:
        """``routes.py`` 不再含任何业务端点（已分别迁移到 ``routes_solve`` /
        ``routes_runs``）。"""

        from field_qc_check.web import routes

        paths = [r.path for r in routes.router.routes]
        # 兼容 shim：路由表为空
        assert paths == []
        # /solve 已迁出
        assert "/solve" not in paths

    def test_routes_runs_module_exposes_routes(self) -> None:
        """``routes_runs.py`` 暴露 /runs/* 三个端点。"""

        from field_qc_check.web import routes_runs

        paths = [r.path for r in routes_runs.router.routes]
        assert "/runs/{run_id}" in paths
        assert "/runs/{run_id}/confirm" in paths
        assert "/runs/{run_id}/export" in paths

    def test_app_mounts_solve_and_runs_routers(self) -> None:
        """``create_app`` 同时挂载 solve_router + runs_router + web_router。"""

        from field_qc_check.web.app import create_app

        app = create_app()
        all_paths: list[str] = []
        for route in app.routes:
            path = getattr(route, "path", "")
            if path.startswith("/api/"):
                all_paths.append(path)
        # /api/v1/solve 应当挂载（来自 solve_router）
        assert "/api/v1/solve" in all_paths
        # /api/v1/runs/{run_id} 等挂载（来自 runs_router）
        assert "/api/v1/runs/{run_id}" in all_paths
        assert "/api/v1/runs/{run_id}/confirm" in all_paths
        assert "/api/v1/runs/{run_id}/export" in all_paths