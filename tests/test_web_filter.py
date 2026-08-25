"""Web 看板 htmx 局部刷新测试（独立任务 · Task 27）。

要点
====

- 验证看板的 **htmx 局部刷新行为**：
  - 优先级筛选按钮 ``hx-get`` → ``GET /runs/{id}/rows?priority=...``
    触发局部替换 ``#rows-container``；
  - 单行勾选 ``hx-post`` → ``POST /runs/{id}/confirm-row``
    触发 ``outerHTML`` 替换该 ``<tr>`` 行；
- 看板模板 ``hx-get`` / ``hx-post`` / ``hx-target`` / ``hx-swap`` 必须配置完整；
- htmx 1.9.10 必须由 base.html 加载（CDN）；
- 与 task 26 ``test_web_dashboard.py`` 互补：task 26 验证整页渲染，
  本文件专注 htmx 局部刷新端点 + 模板配置。

验收
====

- 筛选器 ``hx-get`` URL 拼装正确（run_id + priority 参数）；
- 局部请求 ``HX-Request`` 头存在时端点仍返回 200 + 表格片段；
- 勾选 ``hx-post`` URL 拼装正确（run_id）；
- 勾选后状态推进：API 端 ``state == "confirmed"``；
- base.html 含 htmx 脚本标签。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"
TEMPLATES_DIR = PROJECT_ROOT / "field_qc_check" / "web" / "templates"


# 匹配看板 / 局部片段里 residual row（含 priority class）
ROW_PATTERN = re.compile(r'<tr[^>]*class="row-(?:high|med|low)')

# 匹配「已复核」徽章（局部片段里行级状态标识）
CONFIRMED_BADGE_PATTERN = re.compile(r"已复核")


def _envelope(resp) -> dict:
    """解包 ``{ok, data, error}`` 信封。"""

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
    reviewer: str = "filter-tester",
) -> str:
    """调一次 /solve，返回 run_id。"""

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
        data={"reviewer": reviewer, "baseline_window": "6"},
    )
    assert resp.status_code == 200, resp.text
    return _envelope(resp)["data"]["run_id"]


# ---------- fixtures ----------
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


# ---------- 模板 htmx 配置 ----------
class TestTemplatesHtmxConfig:
    """base.html / dashboard.html / _rows.html 必须包含完整 htmx 配置。"""

    def test_base_html_loads_htmx(self) -> None:
        """base.html 必须加载 htmx 1.9.x（CDN 或本地）。"""

        base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
        assert "htmx" in base.lower(), "base.html 未加载 htmx"
        # 不绑定具体 CDN（unpkg / jsdelivr 都允许），但必须出现脚本标签
        assert "<script" in base
        assert 'src="' in base

    def test_dashboard_filter_buttons_have_hx_get(self) -> None:
        """dashboard.html 筛选按钮必须有 hx-get（指向 /rows 局部端点）。"""

        dashboard = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
        # 必须出现至少 1 个 hx-get
        assert "hx-get=" in dashboard, "dashboard.html 缺 hx-get 配置"
        # 必须指向 /runs/<id>/rows 局部端点
        assert "/rows" in dashboard
        # 必须包含 hx-target + hx-swap + hx-push-url 三个关键属性
        for attr in ("hx-target=", "hx-swap=", "hx-push-url="):
            assert attr in dashboard, f"dashboard.html 缺 {attr}"

    def test_rows_partial_confirm_forms_have_hx_post(self) -> None:
        """_rows.html 每行的复核表单必须有 hx-post（指向 /confirm-row）。"""

        rows_partial = (TEMPLATES_DIR / "_rows.html").read_text(encoding="utf-8")
        assert "hx-post=" in rows_partial, "_rows.html 缺 hx-post 配置"
        assert "/confirm-row" in rows_partial
        # outerHTML 替换单行
        assert 'hx-swap="outerHTML"' in rows_partial
        # 复核表单必含 reviewer 字段
        assert 'name="reviewer"' in rows_partial


# ---------- htmx 筛选器局部刷新 ----------
class TestHtmxPriorityFilter:
    """筛选器 hx-get 触发 /rows 端点局部刷新：测试目标节点、行数、状态码。"""

    def test_hx_get_priority_high_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=high → 200。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "high"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200

    def test_hx_get_priority_med_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=med → 200。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "med"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200

    def test_hx_get_priority_low_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=low → 200。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "low"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200

    def test_hx_get_priority_all_returns_full_table(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=all → 200 + 表格行数 = 全部残差行。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        expected = len(_envelope(api)["data"]["residuals"])

        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "all"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == expected, (
            f"htmx priority=all 行数 {rows} ≠ API 全部残差 {expected}"
        )

    def test_hx_get_priority_filter_matches_summary(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """筛选器行数与 API priority_summary 各档计数一致（high / med / low）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        summary = _envelope(api)["data"]["priority_summary"]

        for level in ("high", "med", "low"):
            expected = summary.get(level, 0)
            resp = client.get(
                f"/runs/{run_id}/rows",
                params={"priority": level},
                headers={"HX-Request": "true"},
            )
            assert resp.status_code == 200
            rows = len(ROW_PATTERN.findall(resp.text))
            assert rows == expected, (
                f"htmx priority={level} 行数 {rows} ≠ summary {expected}"
            )

    def test_hx_get_invalid_priority_falls_back(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """?priority=garbage → 200 + 回退 all。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        total = len(_envelope(api)["data"]["residuals"])

        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "garbage"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        rows = len(ROW_PATTERN.findall(resp.text))
        assert rows == total

    def test_hx_get_unknown_run_returns_404(self, client: TestClient) -> None:
        """不存在 run_id → 404（端点本身是 htmx 局部，不应静默）。"""

        resp = client.get(
            "/runs/deadbeef00000000/rows",
            params={"priority": "all"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 404

    def test_hx_get_partial_contains_table_not_full_page(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """局部片段必须含表格但不含外层 layout（用于 hx-swap innerHTML）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "high"},
            headers={"HX-Request": "true"},
        )
        html = resp.text
        assert "<table" in html
        # 局部片段不应重复渲染外层 dashboard.html 的过滤按钮（避免 htmx swap 嵌套）
        # （允许再次出现 class filter-bar，但不允许 hx-get 再触发 self 替换）
        assert html.count("hx-get=") == 0, (
            "_rows 局部片段不应再触发 hx-get，避免 htmx 替换后再次递归刷新"
        )


# ---------- htmx 单行 confirm 勾选 ----------
class TestHtmxConfirmRow:
    """勾选 hx-post 触发 /confirm-row 端点：测试单行 outerHTML 替换 + 状态推进。"""

    def test_hx_post_confirm_row_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """POST /confirm-row → 200（htmx 单行刷新必备）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "filter-reviewer", "indicator": "antibiotic_use_rate"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200, resp.text

    def test_hx_post_confirm_row_fragment_contains_confirmed_badge(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """勾选后端点返回的片段必须含「已复核」徽章（用于 hx-swap outerHTML 替换行）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "alice", "indicator": "mortality"},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200
        html = resp.text
        assert CONFIRMED_BADGE_PATTERN.search(html) is not None
        assert "alice" in html

    def test_hx_post_confirm_row_advances_run_state(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """勾选后 run 状态推进到 confirmed（API 端 verify）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        # 先确认初始状态为 proposed
        api0 = client.get(f"/api/v1/runs/{run_id}")
        assert _envelope(api0)["data"]["state"] == "proposed"

        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "bob", "indicator": ""},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 200

        # 验证状态推进
        api1 = client.get(f"/api/v1/runs/{run_id}")
        assert _envelope(api1)["data"]["state"] == "confirmed"

    def test_hx_post_confirm_row_idempotent(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """已 confirmed 后再勾选 → 仍 200 + 状态保持 confirmed。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        r1 = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "carol", "indicator": ""},
        )
        assert r1.status_code == 200

        r2 = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "dave", "indicator": ""},
            headers={"HX-Request": "true"},
        )
        assert r2.status_code == 200
        assert CONFIRMED_BADGE_PATTERN.search(r2.text) is not None

        api = client.get(f"/api/v1/runs/{run_id}")
        assert _envelope(api)["data"]["state"] == "confirmed"

    def test_hx_post_confirm_row_missing_reviewer(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """reviewer 缺失 → 4xx（FastAPI form 校验 422 / endpoint 自定义 400）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "", "indicator": ""},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code in (400, 422)

    def test_hx_post_confirm_row_unknown_run(self, client: TestClient) -> None:
        """不存在 run_id → 404。"""

        resp = client.post(
            "/runs/deadbeef00000000/confirm-row",
            data={"reviewer": "x", "indicator": ""},
            headers={"HX-Request": "true"},
        )
        assert resp.status_code == 404


# ---------- htmx 看板交互端到端 ----------
class TestHtmxEndToEnd:
    """solve → 整页看板 → 局部筛选 → 局部勾选 → 整页看板刷新状态。"""

    def test_filter_then_confirm_then_full_page_reflects_state(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """端到端：solve → 筛选 high → 勾选单行 → 整页看板显示已复核。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        # 1) 整页看板
        page = client.get(f"/runs/{run_id}")
        assert page.status_code == 200
        assert "class=\"badge proposed\"" in page.text

        # 2) htmx 筛选 high
        high_resp = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "high"},
            headers={"HX-Request": "true"},
        )
        assert high_resp.status_code == 200
        high_rows = len(ROW_PATTERN.findall(high_resp.text))
        assert high_rows > 0

        # 3) htmx 勾选单行（用某 indicator 名）
        confirm_resp = client.post(
            f"/runs/{run_id}/confirm-row",
            data={"reviewer": "e2e-filter", "indicator": "antibiotic_use_rate"},
            headers={"HX-Request": "true"},
        )
        assert confirm_resp.status_code == 200
        assert CONFIRMED_BADGE_PATTERN.search(confirm_resp.text) is not None

        # 4) 整页看板刷新 → confirmed 徽章
        page2 = client.get(f"/runs/{run_id}")
        assert page2.status_code == 200
        assert "class=\"badge confirmed\"" in page2.text
        assert CONFIRMED_BADGE_PATTERN.search(page2.text) is not None

    def test_filter_high_then_filter_all_swaps_back(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """筛选 high → 筛选 all → 行数恢复全部。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        api = client.get(f"/api/v1/runs/{run_id}")
        total = len(_envelope(api)["data"]["residuals"])
        summary = _envelope(api)["data"]["priority_summary"]

        # 1) high
        r1 = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "high"},
            headers={"HX-Request": "true"},
        )
        assert r1.status_code == 200
        rows1 = len(ROW_PATTERN.findall(r1.text))
        assert rows1 == summary["high"]

        # 2) all
        r2 = client.get(
            f"/runs/{run_id}/rows",
            params={"priority": "all"},
            headers={"HX-Request": "true"},
        )
        assert r2.status_code == 200
        rows2 = len(ROW_PATTERN.findall(r2.text))
        assert rows2 == total
        assert rows2 > rows1  # all 严格大于 high
