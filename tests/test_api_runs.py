"""HTTP /runs/* 端点测试 — 专注于 task 25 拆出的 ``routes_runs.py`` 模块。

要点
====

- ``routes_runs.py`` 承载 ``/runs/{id}`` / ``/runs/{id}/confirm`` /
  ``/runs/{id}/export`` 三端点（task 25 从 ``routes.py`` 拆分）；
- ``POST /api/v1/solve`` 在 ``routes_solve.py``，由 ``test_api_solve.py``
  覆盖；
- 用 ``create_app(runs_dir=tmp_path / 'runs')`` 注入临时 ledger；
- ``TestClient`` 模拟请求，避免依赖真实文件 IO；
- 验证信封 ``{ok, data, error}``、字段完整性、异常路径。

不覆盖
======

- ``POST /api/v1/solve``：见 ``test_api_solve.py``；
- Web 看板渲染：见 ``test_web.py``；
- 完整状态推进链路：见 ``test_api.py::TestEndToEnd``。
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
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


def _solve(
    client: TestClient,
    indicators_bytes: bytes,
    policy_bytes: bytes,
    *,
    reviewer: str = "solver-reviewer",
) -> str:
    """Helper：solve → 返回 run_id。"""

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
        data={"reviewer": reviewer},
    )
    assert resp.status_code == 200, resp.text
    return _envelope(resp)["data"]["run_id"]


# ---------- GET /runs/{run_id} ----------
class TestGetRunRoute:
    """``routes_runs.py::get_run_route`` 端到端断言。"""

    def test_get_run_after_solve(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve → get_run 端到端，含 residuals + summary。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        resp = client.get(f"/api/v1/runs/{run_id}")
        assert resp.status_code == 200, resp.text
        body = _envelope(resp)
        assert body["ok"] is True
        d = body["data"]
        assert d["run_id"] == run_id
        assert d["state"] == "proposed"
        assert d["policy_version"] == "v1.0"
        assert isinstance(d["residuals"], list)
        assert len(d["residuals"]) > 0
        assert "high" in d["priority_summary"]
        assert "med" in d["priority_summary"]
        assert "low" in d["priority_summary"]
        # problem_hash 64 位 hex
        assert isinstance(d["problem_hash"], str)
        assert len(d["problem_hash"]) == 64

    def test_get_run_not_found_returns_404(self, client: TestClient) -> None:
        """不存在 run_id → 404 + not_found。"""

        resp = client.get("/api/v1/runs/deadbeef00000000")
        assert resp.status_code == 404
        body = _envelope(resp)
        assert body["ok"] is False
        assert body["error"]["code"] == "not_found"

    def test_get_run_serves_solver_result_fields(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solver_result 块含 fitted_baselines / status / nfev / infeasible_bounds / meta。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/api/v1/runs/{run_id}")
        d = _envelope(resp)["data"]
        sr = d["solver_result"]
        assert isinstance(sr["fitted_baselines"], dict)
        assert sr["status"] in (0, 1, 2, 3, 4)
        assert isinstance(sr["nfev"], int)
        assert isinstance(sr["infeasible_bounds"], list)
        assert isinstance(sr["meta"], dict)


# ---------- POST /runs/{run_id}/confirm ----------
class TestConfirmRunRoute:
    """``routes_runs.py::confirm_run`` 端到端断言。"""

    def test_confirm_happy_path_advances_state(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """confirm 推状态 proposed → confirmed + reviewer/confirm_at 落盘。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "confirmer-x"},
        )
        assert resp.status_code == 200, resp.text
        body = _envelope(resp)
        assert body["ok"] is True
        d = body["data"]
        assert d["run_id"] == run_id
        assert d["state"] == "confirmed"
        assert d["reviewer"] == "confirmer-x"
        assert d["confirm_at"]

        # 再查 run，state 已变
        resp2 = client.get(f"/api/v1/runs/{run_id}")
        assert resp2.status_code == 200
        assert _envelope(resp2)["data"]["state"] == "confirmed"

    def test_confirm_missing_reviewer_returns_400(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 缺 → 400 + missing_reviewer。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["error"]["code"] == "missing_reviewer"

    def test_confirm_blank_reviewer_returns_400(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 是空白字符串 → 400 + missing_reviewer。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "   "},
        )
        assert resp.status_code == 400
        assert _envelope(resp)["error"]["code"] == "missing_reviewer"

    def test_confirm_unknown_run_returns_404(self, client: TestClient) -> None:
        """不存在的 run_id confirm → 404。"""

        resp = client.post(
            "/api/v1/runs/abcdef0000000000/confirm",
            json={"reviewer": "x"},
        )
        assert resp.status_code == 404
        assert _envelope(resp)["error"]["code"] == "not_found"

    def test_confirm_after_confirm_returns_invalid_transition(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """二次 confirm → 409 invalid_transition。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        # 第一次
        r1 = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "first"},
        )
        assert r1.status_code == 200
        # 第二次
        r2 = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "second"},
        )
        assert r2.status_code == 409
        assert _envelope(r2)["error"]["code"] == "invalid_transition"


# ---------- GET /runs/{run_id}/export ----------
class TestExportRunRoute:
    """``routes_runs.py::export_run_route`` 端到端断言。"""

    def _solve_and_confirm(
        self,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
    ) -> str:
        run_id = _solve(client, indicators_bytes, policy_bytes, reviewer="solver")
        conf = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "signer"},
        )
        assert conf.status_code == 200
        return run_id

    def test_export_returns_xlsx_with_audit_fields(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """export 返回 Excel 流 + 审计字段 + 至少 1 行 high 残差。"""

        run_id = self._solve_and_confirm(client, indicators_bytes, policy_bytes)

        resp = client.get(f"/api/v1/runs/{run_id}/export?reviewer=exporter")
        assert resp.status_code == 200, resp.text
        assert (
            "spreadsheetml.sheet"
            in resp.headers.get("content-type", "")
        )
        assert (
            "attachment"
            in resp.headers.get("content-disposition", "")
        )
        # 自定义审计 header
        assert resp.headers.get("x-run-id") == run_id
        assert resp.headers.get("x-policy-version") == "v1.0"

        wb = openpyxl.load_workbook(io.BytesIO(resp.content), read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        header = rows[0]
        # header 含审计字段
        assert "reviewer" in header
        assert "confirm_at" in header
        assert "policy_version" in header
        assert "exported_at" in header
        # 至少 1 行数据
        assert len(rows) >= 2
        # 第一条数据的 reviewer 列非空
        reviewer_idx = header.index("reviewer")
        assert rows[1][reviewer_idx] == "exporter"
        wb.close()

    def test_export_not_confirmed_returns_invalid_transition(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """未 confirm 就 export → 409 invalid_transition。"""

        # 只 solve，不 confirm
        run_id = _solve(client, indicators_bytes, policy_bytes)

        resp = client.get(f"/api/v1/runs/{run_id}/export?reviewer=x")
        assert resp.status_code == 409
        body = _envelope(resp)
        assert body["error"]["code"] == "invalid_transition"

    def test_export_unknown_run_returns_404(self, client: TestClient) -> None:
        """不存在的 run_id export → 404。"""

        resp = client.get("/api/v1/runs/deadbeef00000000/export?reviewer=x")
        assert resp.status_code == 404
        assert _envelope(resp)["error"]["code"] == "not_found"

    def test_export_after_exported_returns_immutable(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """已 exported 再 export → 409 immutable（terminal 拦截）。"""

        run_id = self._solve_and_confirm(client, indicators_bytes, policy_bytes)
        # 第一次 export
        r1 = client.get(f"/api/v1/runs/{run_id}/export?reviewer=first")
        assert r1.status_code == 200
        # 第二次 export → immutable
        r2 = client.get(f"/api/v1/runs/{run_id}/export?reviewer=second")
        assert r2.status_code == 409
        assert _envelope(r2)["error"]["code"] == "immutable"


# ---------- 路由模块结构 ----------
class TestRunsModuleImports:
    """``routes_runs.py`` 模块结构与导入隔离。"""

    def test_routes_runs_module_isolated(self) -> None:
        """``routes_runs`` 模块独立、可单独导入。"""

        from field_qc_check.web import routes_runs

        assert routes_runs.router is not None
        paths = [r.path for r in routes_runs.router.routes]
        # 路由表只含三个 /runs/* 端点
        assert "/runs/{run_id}" in paths
        assert "/runs/{run_id}/confirm" in paths
        assert "/runs/{run_id}/export" in paths
        assert "/solve" not in paths

    def test_routes_module_is_now_empty(self) -> None:
        """``routes.py`` 不再含 ``/runs/*`` 端点（已迁移到 ``routes_runs``）。"""

        from field_qc_check.web import routes

        paths = [r.path for r in routes.router.routes]
        assert paths == []
        assert "/runs/{run_id}" not in paths
        assert "/runs/{run_id}/confirm" not in paths
        assert "/runs/{run_id}/export" not in paths
        assert "/solve" not in paths

    def test_routes_runs_uses_ledger_state_source(self) -> None:
        """``routes_runs`` 委托 ``ledger.state`` 真源（task 21 拆分）。"""

        from field_qc_check.web import routes_runs
        from field_qc_check.ledger import state

        # 路由模块从 ledger.state 导入 confirm / export_run 等
        assert routes_runs.confirm is state.confirm
        assert routes_runs.export_run is state.export_run
        assert routes_runs.InvalidTransition is state.InvalidTransition
        assert routes_runs.ImmutableRecordError is state.ImmutableRecordError
        assert routes_runs.ReviewerRequiredError is state.ReviewerRequiredError
