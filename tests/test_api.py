"""HTTP API 测试 — 覆盖 ``POST /solve`` / ``GET /runs/{id}`` / ``POST /confirm`` / ``GET /export``。

要点
====

- 用 ``create_app(runs_dir=tmp_path / 'runs')`` 注入临时 ledger；
- 走 ``TestClient`` 模拟 multipart 上传，避免依赖文件 IO；
- 全链路断言：solve → show → confirm → export 端到端 + 状态推进；
- 异常路径：非法 Excel / 缺 reviewer / 非法 run_id / 状态机非法跳转。
"""

from __future__ import annotations

import io
import json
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


# ---------- health ----------
class TestHealth:
    def test_health_endpoint(self, client: TestClient) -> None:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = _envelope(resp)
        assert body["ok"] is True
        assert body["data"]["status"] == "up"
        assert body["error"] is None


# ---------- POST /solve ----------
class TestSolve:
    def test_solve_happy_path(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """上传合法 Excel + policy → 200 + run_id + 残差计数 + summary。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "api-tester", "baseline_window": "6"},
        )
        assert resp.status_code == 200, resp.text
        body = _envelope(resp)
        assert body["ok"] is True
        assert body["error"] is None
        data = body["data"]
        assert isinstance(data["run_id"], str)
        assert len(data["run_id"]) == 32
        assert data["reviewer"] == "api-tester"
        assert data["policy_version"] == "v1.0"
        assert data["residual_count"] > 0
        assert "high" in data["summary"]
        assert "med" in data["summary"]
        assert "low" in data["summary"]
        assert data["solver_meta"]["status"] in (0, 1, 2, 3, 4)

    def test_solve_invalid_excel(self, client: TestClient, policy_bytes: bytes) -> None:
        """上传非法 Excel → 400 + 可读 error。"""

        # 构造空文件（excel 头不对也行，反正解析会失败）
        bad = b"not an excel file at all"
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", bad, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "api-tester"},
        )
        assert resp.status_code in (400, 422), resp.text

    def test_solve_invalid_policy(
        self, client: TestClient, indicators_bytes: bytes
    ) -> None:
        """上传非法 policy JSON → 400。"""

        bad = b"{not valid json"
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", bad, "application/json"),
            },
            data={"reviewer": "api-tester"},
        )
        assert resp.status_code == 400, resp.text
        body = _envelope(resp)
        assert body["ok"] is False
        assert body["error"]["code"] == "bad_policy"

    def test_solve_baseline_window_out_of_range(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """baseline_window 越界 → 400。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "api-tester", "baseline_window": "30"},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["error"]["code"] == "bad_window"


# ---------- GET /runs/{id} ----------
class TestGetRun:
    def test_get_run_after_solve(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve → get_run 端到端，含 residuals + summary。"""

        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "api-tester"},
        )
        assert resp.status_code == 200
        run_id = _envelope(resp)["data"]["run_id"]

        resp2 = client.get(f"/api/v1/runs/{run_id}")
        assert resp2.status_code == 200
        body = _envelope(resp2)
        assert body["ok"] is True
        d = body["data"]
        assert d["run_id"] == run_id
        assert d["state"] == "proposed"
        assert d["policy_version"] == "v1.0"
        assert isinstance(d["residuals"], list)
        assert len(d["residuals"]) > 0
        assert "high" in d["priority_summary"]

    def test_get_run_not_found(self, client: TestClient) -> None:
        """不存在 run_id → 404 + 可读 error。"""

        resp = client.get("/api/v1/runs/deadbeef00000000")
        assert resp.status_code == 404
        body = _envelope(resp)
        assert body["ok"] is False
        assert body["error"]["code"] == "not_found"


# ---------- POST /runs/{id}/confirm ----------
class TestConfirmRun:
    def _solve(self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes) -> str:
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "solver-reviewer"},
        )
        assert resp.status_code == 200
        return _envelope(resp)["data"]["run_id"]

    def test_confirm_happy_path(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """confirm 推状态 proposed → confirmed + reviewer/confirm_at 落盘。"""

        run_id = self._solve(client, indicators_bytes, policy_bytes)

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

    def test_confirm_missing_reviewer(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 缺 → 400。"""

        run_id = self._solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["error"]["code"] == "missing_reviewer"

    def test_confirm_blank_reviewer(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 是空字符串 → 400。"""

        run_id = self._solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "   "},
        )
        assert resp.status_code == 400
        body = _envelope(resp)
        assert body["error"]["code"] == "missing_reviewer"

    def test_confirm_unknown_run(self, client: TestClient) -> None:
        """不存在的 run_id confirm → 404。"""

        resp = client.post(
            "/api/v1/runs/abcdef0000000000/confirm",
            json={"reviewer": "x"},
        )
        assert resp.status_code == 404


# ---------- GET /runs/{id}/export ----------
class TestExportRun:
    def _solve_and_confirm(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> str:
        run_id_resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "solver"},
        )
        run_id = _envelope(run_id_resp)["data"]["run_id"]
        conf_resp = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "signer"},
        )
        assert conf_resp.status_code == 200
        return run_id

    def test_export_returns_xlsx(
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

    def test_export_not_confirmed(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """未 confirm 就 export → 409 invalid_transition。"""

        # 只 solve，不 confirm
        resp = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "x"},
        )
        run_id = _envelope(resp)["data"]["run_id"]

        resp2 = client.get(f"/api/v1/runs/{run_id}/export?reviewer=x")
        assert resp2.status_code == 409
        body = _envelope(resp2)
        assert body["error"]["code"] == "invalid_transition"

    def test_export_unknown_run(self, client: TestClient) -> None:
        resp = client.get("/api/v1/runs/deadbeef00000000/export?reviewer=x")
        assert resp.status_code == 404


# ---------- 端到端全链路 ----------
class TestEndToEnd:
    def test_full_chain(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve → get → confirm → export 全链路。"""

        # 1) solve
        r1 = client.post(
            "/api/v1/solve",
            files={
                "indicators": ("indicators.xlsx", indicators_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "policy": ("policy.json", policy_bytes, "application/json"),
            },
            data={"reviewer": "chain"},
        )
        assert r1.status_code == 200
        run_id = _envelope(r1)["data"]["run_id"]

        # 2) get
        r2 = client.get(f"/api/v1/runs/{run_id}")
        assert r2.status_code == 200
        assert _envelope(r2)["data"]["state"] == "proposed"

        # 3) confirm
        r3 = client.post(
            f"/api/v1/runs/{run_id}/confirm",
            json={"reviewer": "chain-confirm"},
        )
        assert r3.status_code == 200
        assert _envelope(r3)["data"]["state"] == "confirmed"

        # 4) export
        r4 = client.get(f"/api/v1/runs/{run_id}/export?reviewer=chain-export")
        assert r4.status_code == 200
        assert "spreadsheetml.sheet" in r4.headers["content-type"]

        # 5) 二次 export 仍然是 exported，不抛错（immutable 是状态再次推进的报错，二次 export 不会推进状态）
        # 但已经 exported，再次调用 export 会被 confirm 守卫拒绝吗？— export_run 守卫 confirmed→exported；
        # 已 exported → terminal → ImmutableRecordError → 409
        r5 = client.get(f"/api/v1/runs/{run_id}/export?reviewer=chain-export")
        assert r5.status_code == 409
        body = _envelope(r5)
        assert body["error"]["code"] == "immutable"
