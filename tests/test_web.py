"""Web 看板测试 — Jinja2 渲染 + htmx 局部刷新 + 复核勾选。

要点
====

- 用 ``create_app(runs_dir=tmp_path / 'runs')`` 注入临时 ledger；
- 走 ``TestClient`` 模拟整页请求 + htmx 局部请求（``HX-Request`` 头）；
- 端到端断言：solve → 看板渲染 → 筛选 → 单行复核 → 看板状态推进；
- 看板 / 局部片段的行数断言（用 ``re.findall(r'<tr [^>]*class="row-', html)``）。

注
--

- 不依赖前端 JS 加载；htmx 由浏览器侧执行，测试仅模拟请求；
- 静态资源路径（/static）若未挂载不影响测试（仅看板渲染需要）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"


# ---------- regex 工具 ----------
# 匹配看板 / 局部片段里 residual row（含 priority class）
ROW_PATTERN = re.compile(r'<tr[^>]*class="row-(?:high|med|low)')
# 匹配「已复核」徽章
CONFIRMED_BADGE_PATTERN = re.compile(r'已复核')


def _envelope(resp) -> dict[str, Any]:
    """解包 ``{ok, data, error}`` 信封（与 test_api.py 一致）。"""

    body = resp.json()
    if isinstance(body, dict) and "detail" in body and "ok" not in body:
        detail = body["detail"]
        if isinstance(detail, dict) and ("ok" in detail or "error" in detail or "data" in detail):
            return detail
    return body


def _solve(client: TestClient, indicators_bytes: bytes, policy_bytes: bytes, reviewer: str = "smoke") -> str:
    """调一次 /solve，返回 run_id。"""

    resp = client.post(
        "/api/v1/solve",
        files={
            "indicators": ("indicators.xlsx", indicators_bytes,
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            "policy": ("policy.json", policy_bytes, "application/json"),
        },
        data={"reviewer": reviewer, "baseline_window": "6"},
    )
    assert resp.status_code == 200, resp.text
    return _envelope(resp)["data"]["run_id"]


# ---------- fixture ----------
@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    from field_qc_check.web.app import create_app

    runs_dir = tmp_path / "runs"
    app = create_app(runs_dir=runs_dir)
    return TestClient(app)


@pytest.fixture
def indicators_bytes() -> bytes:
    return (FIXTURES_DIR / "indicators.xlsx").read_bytes()


@pytest.fixture
def policy_bytes() -> bytes:
    return (FIXTURES_DIR / "policy.json").read_text(encoding="utf-8").encode("utf-8")


# ---------- / + /runs 入口 ----------
class TestRunsIndex:
    def test_root_redirects_to_runs(self, client: TestClient) -> None:
        """GET / → 303 → /runs。"""

        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/runs"

    def test_runs_index_renders_empty(
        self, client: TestClient
    ) -> None:
        """无 run → 200 + 空提示。"""

        resp = client.get("/runs")
        assert resp.status_code == 200
        html = resp.text
        assert "暂无 run" in html

    def test_runs_index_lists_recent_runs(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve 后 /runs 列表包含 run_id 前 8 位 + 跳链。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get("/runs")
        assert resp.status_code == 200
        html = resp.text
        assert run_id[:8] in html
        assert f"/runs/{run_id}" in html


# ---------- 主看板 ----------
class TestDashboard:
    def test_dashboard_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve → /runs/{id} → 200 + 残差行数 = API residual_count。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        # 先拿 API 期望的 residual_count
        api = client.get(f"/api/v1/runs/{run_id}")
        assert api.status_code == 200
        expected_count = len(_envelope(api)["data"]["residuals"])
        assert expected_count > 0

        resp = client.get(f"/runs/{run_id}")
        assert resp.status_code == 200
        html = resp.text
        # 关键元素：状态徽章 + 优先级筛选按钮 + htmx 脚本
        assert "class=\"badge proposed\"" in html
        assert "优先级筛选" in html
        assert "hx-get=" in html
        assert "htmx" in html

        # 行数断言（与 fixture 期望一致）
        rows_in_html = len(ROW_PATTERN.findall(html))
        assert rows_in_html == expected_count, (
            f"dashboard residual rows {rows_in_html} ≠ API residual_count {expected_count}"
        )

    def test_dashboard_not_found(self, client: TestClient) -> None:
        """不存在的 run_id → 404。"""

        resp = client.get("/runs/deadbeef00000000")
        assert resp.status_code == 404

    def test_dashboard_priority_filter_default_all(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """默认 priority=all → 行数 = 全部残差。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        assert resp.status_code == 200

        api = client.get(f"/api/v1/runs/{run_id}")
        expected_count = len(_envelope(api)["data"]["residuals"])
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == expected_count

    def test_dashboard_summary_counts_match_api(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板 summary 计数与 API 摘要一致。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text

        api = client.get(f"/api/v1/runs/{run_id}")
        summary = _envelope(api)["data"]["priority_summary"]
        # 摘要值出现在 HTML（多次出现：sidebar + 卡片）
        for k in ("high", "med", "low", "total"):
            assert str(summary.get(k, 0)) in html


# ---------- htmx 局部端点：rows ----------
class TestRowsPartial:
    def test_rows_partial_priority_high(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=high → 行数 = API summary.high。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        api = client.get(f"/api/v1/runs/{run_id}")
        high_count = _envelope(api)["data"]["priority_summary"]["high"]
        assert high_count > 0

        resp = client.get(f"/runs/{run_id}/rows?priority=high")
        assert resp.status_code == 200
        # 局部片段只需返回表格片段（不包含外层 dashboard.html）
        html = resp.text
        assert "<table" in html
        rows = len(ROW_PATTERN.findall(html))
        assert rows == high_count

    def test_rows_partial_priority_med(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=med → 行数 = API summary.med。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        med_count = _envelope(api)["data"]["priority_summary"]["med"]

        resp = client.get(f"/runs/{run_id}/rows?priority=med")
        assert resp.status_code == 200
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == med_count

    def test_rows_partial_priority_all(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=all → 行数 = 全部残差。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        total = len(_envelope(api)["data"]["residuals"])

        resp = client.get(f"/runs/{run_id}/rows?priority=all")
        assert resp.status_code == 200
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == total

    def test_rows_partial_invalid_priority_falls_back_to_all(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """非法 priority 值 → 回退 all。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        total = len(_envelope(api)["data"]["residuals"])

        resp = client.get(f"/runs/{run_id}/rows?priority=garbage")
        assert resp.status_code == 200
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == total

    def test_rows_partial_run_not_found(self, client: TestClient) -> None:
        resp = client.get("/runs/deadbeef00000000/rows?priority=all")
        assert resp.status_code == 404


# ---------- htmx 局部端点：confirm-row ----------
class TestConfirmRowPartial:
    def test_confirm_row_proposed_to_confirmed(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """POST /confirm-row → 200 + 含「已复核」徽章。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "row-checker", "indicator": "antibiotic_use_rate"},
        )
        assert resp.status_code == 200, resp.text
        html = resp.text
        assert "已复核" in html
        assert "row-checker" in html

        # 状态确实推进
        api = client.get(f"/api/v1/runs/{run_id}")
        assert _envelope(api)["data"]["state"] == "confirmed"

    def test_confirm_row_idempotent_when_already_confirmed(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """二次 confirm-row → 仍 200 + 状态保持 confirmed。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        # 第一次
        r1 = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "x", "indicator": ""},
        )
        assert r1.status_code == 200
        # 第二次（已 confirmed → LedgerStateError 被吞）
        r2 = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "y", "indicator": ""},
        )
        assert r2.status_code == 200
        assert "已复核" in r2.text

    def test_confirm_row_missing_reviewer(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 缺失 → 400。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "", "indicator": "antibiotic_use_rate"},
        )
        # FastAPI form 校验 → 422 或 endpoint 自定义 400
        assert resp.status_code in (400, 422)

    def test_confirm_row_unknown_run(self, client: TestClient) -> None:
        resp = client.post(
            "/runs/deadbeef00000000/confirm-row",
            data={"reviewer": "x", "indicator": ""},
        )
        assert resp.status_code == 404


# ---------- htmx 局部端点：confirm-run ----------
class TestConfirmRunPartial:
    def test_confirm_run_via_hx_post(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """POST /confirm-run（JSON body）→ 200 + 状态推进。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        resp = client.post(
            f"/runs/{run_id}/confirm-run",
            json={"reviewer": "bulk-signer"},
        )
        assert resp.status_code == 200, resp.text

        api = client.get(f"/api/v1/runs/{run_id}")
        assert _envelope(api)["data"]["state"] == "confirmed"

    def test_confirm_run_missing_reviewer(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 缺失 → 400。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(f"/runs/{run_id}/confirm-run", json={})
        assert resp.status_code == 400


# ---------- 端到端：solve → 看板 → 局部复核 → 看板状态显示已复核 ----------
class TestEndToEndWebFlow:
    def test_solve_to_dashboard_to_confirm_flow(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """整链路：API solve → 看板渲染 → 局部复核 → 看板刷新显示已复核。"""

        # 1) solve
        run_id = _solve(client, indicators_bytes, policy_bytes)

        # 2) 看板
        resp = client.get(f"/runs/{run_id}")
        assert resp.status_code == 200
        html = resp.text
        # proposed 状态
        assert "class=\"badge proposed\"" in html
        # 残差行数与 API 一致
        api = client.get(f"/api/v1/runs/{run_id}")
        expected_rows = len(_envelope(api)["data"]["residuals"])
        assert len(ROW_PATTERN.findall(html)) == expected_rows

        # 3) 局部复核（htmx POST）
        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "e2e-reviewer", "indicator": "mortality"},
        )
        assert resp.status_code == 200
        assert "已复核" in resp.text

        # 4) 再查看板：状态已变 confirmed + 行级「已复核」徽章出现
        resp2 = client.get(f"/runs/{run_id}")
        assert resp2.status_code == 200
        html2 = resp2.text
        assert "class=\"badge confirmed\"" in html2
        assert CONFIRMED_BADGE_PATTERN.search(html2) is not None

    def test_filter_reduces_rows_on_dashboard(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板 default=all → 高优筛选 行数减少。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        summary = _envelope(api)["data"]["priority_summary"]
        total = len(_envelope(api)["data"]["residuals"])

        # all
        all_resp = client.get(f"/runs/{run_id}/rows?priority=all")
        all_rows = len(ROW_PATTERN.findall(all_resp.text))
        assert all_rows == total

        # high
        high_resp = client.get(f"/runs/{run_id}/rows?priority=high")
        high_rows = len(ROW_PATTERN.findall(high_resp.text))
        assert high_rows == summary["high"]
        assert high_rows < all_rows  # 筛选后行数严格小于全部