"""Web 看板 dashboard 表格渲染测试（独立任务 · Task 26）。

要点
====

- 验证 ``templates/base.html + dashboard.html`` 通过 ``GET /runs/{run_id}``
  渲染残差表行；
- 表格列 = 科室 / 单病种 / 月份 / 指标 / 观测值 / 基线 / 残差 / z_score
  / 优先级；
- 文案不使用「ceres-solver / solver」字样，使用业务词「拟合」「核对」
  「整改」；
- 仅校验模板渲染 + 基础 CSS（不引入 SPA / 不引入 htmx 交互测试）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"
TEMPLATES_DIR = PROJECT_ROOT / "field_qc_check" / "web" / "templates"


# 看板 / 局部片段里 residual row（含 priority class）
ROW_PATTERN = re.compile(r'<tr[^>]*class="row-(?:high|med|low)')

# 表格必须包含的列（业务列名）
EXPECTED_COLUMN_HEADERS = (
    "科室",
    "单病种",
    "月份",
    "指标",
    "观测值",
    "基线",
    "残差",
    "z_score",
    "优先级",
)


def _envelope(resp) -> dict:
    """解包 ``{ok, data, error}`` 信封。"""

    body = resp.json()
    if isinstance(body, dict) and "detail" in body and "ok" not in body:
        detail = body["detail"]
        if isinstance(detail, dict) and ("ok" in detail or "error" in detail or "data" in detail):
            return detail
    return body


def _solve(client: TestClient, indicators_bytes: bytes, policy_bytes: bytes, reviewer: str = "dashboard") -> str:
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


# ---------- 模板文件存在性 ----------
class TestTemplatesPresent:
    def test_base_html_exists(self) -> None:
        """base.html 必须存在。"""

        assert (TEMPLATES_DIR / "base.html").exists()

    def test_dashboard_html_exists(self) -> None:
        """dashboard.html 必须存在。"""

        assert (TEMPLATES_DIR / "dashboard.html").exists()

    def test_no_spa_framework_introduced(self) -> None:
        """模板中不得引入 SPA 框架（react/vue/angular/svelte 等）。"""

        # dashboard.html 引用了 htmx（不算 SPA 框架，规则 4 允许）
        dashboard = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
        base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
        combined = dashboard + "\n" + base
        for forbidden in (
            "react",
            "vue",
            "@angular",
            "svelte",
            "createRoot",
            "createApp(",
            "mount(",
        ):
            assert forbidden.lower() not in combined.lower(), (
                f"SPA 痕迹 '{forbidden}' 不应出现在 dashboard / base.html"
            )

    def test_no_ceres_or_solver_jargon_in_templates(self) -> None:
        """模板文案不使用 ceres / solver 等源 repo 字样。"""

        dashboard = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
        base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
        for forbidden in ("ceres", "solver", "least_squares", "least-squares"):
            assert forbidden.lower() not in (dashboard + "\n" + base).lower(), (
                f"模板中出现源 repo 字样 '{forbidden}'"
            )


# ---------- 看板渲染 ----------
class TestDashboardRender:
    def test_dashboard_returns_200(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """solve → GET /runs/{id} → 200。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        assert resp.status_code == 200
        # 必须是 HTML
        assert "text/html" in resp.headers.get("content-type", "")

    def test_dashboard_renders_all_required_columns(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板表格必须含 9 个业务列（与 spec 一致）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text
        for col in EXPECTED_COLUMN_HEADERS:
            assert col in html, f"看板表格缺少业务列：{col}"

    def test_dashboard_row_count_matches_api(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板残差表行数 = API 返回的 residual_count。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)

        api = client.get(f"/api/v1/runs/{run_id}")
        expected_count = len(_envelope(api)["data"]["residuals"])
        assert expected_count > 0

        resp = client.get(f"/runs/{run_id}")
        rows_in_html = len(ROW_PATTERN.findall(resp.text))
        assert rows_in_html == expected_count, (
            f"看板残差行 {rows_in_html} ≠ API 残差行 {expected_count}"
        )

    def test_dashboard_renders_residual_values(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板行必须展示残差数值字段（observed / baseline / residual / z_score）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text

        # 表头必须出现
        for header in ("观测值", "基线", "残差", "z_score"):
            assert header in html, f"看板缺列表头：{header}"

        # 取第一条 API 残差验证至少一行内含 observed 值
        api = client.get(f"/api/v1/runs/{run_id}")
        first_residual = _envelope(api)["data"]["residuals"][0]
        observed = first_residual.get("observed")
        # 看板格式化为 2 位小数
        formatted = f"{float(observed):.2f}"
        assert formatted in html, (
            f"看板首行未渲染 observed={formatted}（API 返回 {observed}）"
        )

    def test_dashboard_renders_priority_badge(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板每行的优先级徽章必须出现。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text
        # 三种优先级徽章至少各出现一次
        for p in ("high", "med", "low"):
            # 看板行的 priority class
            assert f'class="badge {p}"' in html, f"看板缺少优先级徽章：{p}"

    def test_dashboard_runs_not_found_returns_404(self, client: TestClient) -> None:
        """不存在 run_id → 404。"""

        resp = client.get("/runs/deadbeef00000000")
        assert resp.status_code == 404

    def test_dashboard_uses_jinja2_no_spa(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板使用 Jinja2 服务端渲染（HTML 直接含数据），不依赖客户端 SPA。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text
        # 直接渲染的字段：run_id 前 8 位 + 残差数据
        assert run_id[:8] in html
        # 必须至少有 1 条 tr 行（不只是空状态）
        assert "<tr" in html


# ---------- 看板文案与样式 ----------
class TestDashboardWordingAndStyle:
    def test_business_wording_used(self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes) -> None:
        """看板使用业务词（核对 / 整改 / 优先级）。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text
        for kw in ("核对", "整改", "优先级"):
            assert kw in html, f"看板缺少业务词：{kw}"

    def test_no_jargon_terms_leak(
        self, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """看板正文不出现源 repo / 数学术语。"""

        run_id = _solve(client, indicators_bytes, policy_bytes)
        resp = client.get(f"/runs/{run_id}")
        html = resp.text.lower()
        for forbidden in ("ceres", "least squares", "least_squares", "scipy.optimize"):
            assert forbidden not in html, f"看板出现源 repo / 数学术语：{forbidden}"

    def test_inline_css_present(self) -> None:
        """base.html 含 inline CSS（避免外链依赖）。"""

        base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
        assert "<style>" in base
        assert "background" in base or "color" in base
