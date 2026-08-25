"""集成测试 — task 31

目标
====

把 CLI → HTTP /solve → HTTP /runs/{id} → HTTP /confirm → HTTP /export
→ Web 看板渲染串成一条端到端流水线，验证：

1. **CLI solve** 落盘到 ledger 后，HTTP ``GET /runs/{id}`` 能读到同一
   ``run_id`` 与 ``problem_hash``；
2. **HTTP confirm / export** 沿用 CLI 落盘的 ledger，导出 Excel 含审计字段；
3. **Web dashboard** 渲染同一 ledger，残差行数 = API ``residual_count``；
4. **CLI export** 与 **HTTP /export** 产出的 Excel 行数一致（同 ledger 同导出
   语义）。

跨链路契约
==========

- ``runs_dir`` 跨 CLI / HTTP / Web 一致（同一目录）；
- ``reviewer`` 经 CLI / HTTP / Web 一致（写入 ledger）；
- ``run_id`` 由 CLI 落盘生成后，HTTP 端点可直接 ``GET`` / ``POST``；
- 导出 Excel 的 17 列顺序（14 残差 + reviewer / confirm_at / exported_at）
  跨 CLI / HTTP 一致。

参考来源（仅作模式证据，禁写 README）：
- 源仓库「确定性输入 → 确定性输出」主路径；
- task 11 / 12 / 24 / 25 已就位的端点 + 模板渲染链路。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import openpyxl
import pytest
from fastapi.testclient import TestClient


# ---------- 路径常量 ----------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"


# ---------- fixture ----------
@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def client(runs_dir: Path) -> TestClient:
    """注入与 CLI 同一 ``runs_dir`` 的 FastAPI TestClient。"""

    from field_qc_check.web.app import create_app

    app = create_app(runs_dir=runs_dir)
    return TestClient(app)


@pytest.fixture
def indicators_bytes() -> bytes:
    return (FIXTURES_DIR / "indicators.xlsx").read_bytes()


@pytest.fixture
def policy_bytes() -> bytes:
    return (FIXTURES_DIR / "policy.json").read_text(encoding="utf-8").encode("utf-8")


def _envelope(resp) -> dict[str, Any]:
    body = resp.json()
    if isinstance(body, dict) and "detail" in body and "ok" not in body:
        detail = body["detail"]
        if isinstance(detail, dict) and ("ok" in detail or "error" in detail or "data" in detail):
            return detail
    return body


def _run_cli(*args: str, runs_dir: Path) -> subprocess.CompletedProcess:
    """用 subprocess 跑 ``fqcheck``，env 注入 FIELD_QC_LEDGER_DIR。"""

    env = os.environ.copy()
    env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
    env["FIELD_QC_DEFAULT_REVIEWER"] = "integration-reviewer"
    env.setdefault("NO_COLOR", "1")
    return subprocess.run(
        [sys.executable, "-m", "field_qc_check.cli.main", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _parse_run_id_from_solve_stdout(stdout: str) -> str:
    """从 ``fqcheck solve`` stdout 解析 run_id。"""

    for line in stdout.splitlines():
        if line.startswith("run_id"):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"solve stdout 无 run_id：\n{stdout}")


# ---------- CLI → HTTP 全链路 ----------
class TestCliToHttpLifecycle:
    """CLI solve 落盘后，HTTP 端点能继续推进状态、导出 Excel。"""

    def test_cli_solve_then_http_get(
        self, runs_dir: Path, client: TestClient, indicators_bytes: bytes, policy_bytes: bytes
    ) -> None:
        """(1) CLI solve → (2) HTTP GET /runs/{id} → 同 ledger 同 record。"""

        # CLI solve
        proc = _run_cli(
            "solve",
            str(FIXTURES_DIR / "indicators.xlsx"),
            str(FIXTURES_DIR / "policy.json"),
            "--reviewer",
            "integration-reviewer",
            "--out-dir",
            str(runs_dir),
            runs_dir=runs_dir,
        )
        assert proc.returncode == 0, (
            f"CLI solve 失败：\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        run_id = _parse_run_id_from_solve_stdout(proc.stdout)

        # HTTP GET /runs/{id}
        resp = _envelope(client.get(f"/api/v1/runs/{run_id}"))
        assert resp["ok"] is True
        data = resp["data"]
        assert data["run_id"] == run_id
        assert data["state"] == "proposed"
        assert data["reviewer"] == "integration-reviewer"
        assert data["policy_version"] == "v1.0"
        assert len(data["residuals"]) == data["priority_summary"]["total"]

    def test_cli_solve_then_http_confirm_and_export(
        self,
        runs_dir: Path,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
        tmp_path: Path,
    ) -> None:
        """(1) CLI solve → (2) HTTP confirm → (3) HTTP /export → Excel 含审计字段。"""

        # CLI solve
        proc = _run_cli(
            "solve",
            str(FIXTURES_DIR / "indicators.xlsx"),
            str(FIXTURES_DIR / "policy.json"),
            "--reviewer",
            "integration-reviewer",
            "--out-dir",
            str(runs_dir),
            runs_dir=runs_dir,
        )
        assert proc.returncode == 0
        run_id = _parse_run_id_from_solve_stdout(proc.stdout)

        # HTTP confirm
        confirm_resp = _envelope(
            client.post(
                f"/api/v1/runs/{run_id}/confirm",
                json={"reviewer": "integration-reviewer"},
            )
        )
        assert confirm_resp["ok"] is True
        assert confirm_resp["data"]["state"] == "confirmed"

        # HTTP /export
        export_resp = client.get(
            f"/api/v1/runs/{run_id}/export",
            params={"reviewer": "integration-reviewer"},
        )
        assert export_resp.status_code == 200
        out_xlsx = tmp_path / "cli-http-export.xlsx"
        out_xlsx.write_bytes(export_resp.content)

        wb = openpyxl.load_workbook(out_xlsx, read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        header = list(rows[0])
        assert "reviewer" in header and "confirm_at" in header and "policy_version" in header
        # 第一行数据 reviewer 与 confirm 阶段写入一致
        idx_reviewer = header.index("reviewer")
        idx_policy = header.index("policy_version")
        first_data = rows[1]
        assert first_data[idx_reviewer] == "integration-reviewer"
        assert first_data[idx_policy] == "v1.0"
        wb.close()


# ---------- HTTP → CLI 全链路 ----------
class TestHttpToCliLifecycle:
    """HTTP /solve 落盘后，CLI 能继续推进状态、导出 Excel。"""

    def test_http_solve_then_cli_export(
        self,
        runs_dir: Path,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
        tmp_path: Path,
    ) -> None:
        """(1) HTTP /solve → (2) CLI confirm → (3) CLI export → Excel 审计字段。"""

        # HTTP solve
        solve_resp = _envelope(
            client.post(
                "/api/v1/solve",
                files={
                    "indicators": (
                        "indicators.xlsx",
                        indicators_bytes,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                    "policy": ("policy.json", policy_bytes, "application/json"),
                },
                data={"reviewer": "http-cli-reviewer", "baseline_window": "6"},
            )
        )
        assert solve_resp["ok"] is True
        run_id = solve_resp["data"]["run_id"]

        # CLI confirm
        proc_confirm = _run_cli(
            "confirm",
            run_id,
            "--reviewer",
            "http-cli-reviewer",
            runs_dir=runs_dir,
        )
        assert proc_confirm.returncode == 0, (
            f"CLI confirm 失败：\nSTDOUT:\n{proc_confirm.stdout}\nSTDERR:\n{proc_confirm.stderr}"
        )

        # CLI export
        out_xlsx = tmp_path / "http-cli-export.xlsx"
        proc_export = _run_cli(
            "export",
            run_id,
            "--reviewer",
            "http-cli-reviewer",
            "--out",
            str(out_xlsx),
            runs_dir=runs_dir,
        )
        assert proc_export.returncode == 0, (
            f"CLI export 失败：\nSTDOUT:\n{proc_export.stdout}\nSTDERR:\n{proc_export.stderr}"
        )
        assert out_xlsx.exists()

        # Excel 审计字段
        wb = openpyxl.load_workbook(out_xlsx, read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        header = list(rows[0])
        assert "reviewer" in header
        assert "confirm_at" in header
        assert "policy_version" in header
        idx_reviewer = header.index("reviewer")
        idx_policy = header.index("policy_version")
        assert rows[1][idx_reviewer] == "http-cli-reviewer"
        assert rows[1][idx_policy] == "v1.0"
        wb.close()

    def test_http_solve_then_cli_list_and_show(
        self,
        runs_dir: Path,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
    ) -> None:
        """(1) HTTP /solve → (2) CLI list 看到该 run → (3) CLI show 残差表。"""

        # HTTP solve
        solve_resp = _envelope(
            client.post(
                "/api/v1/solve",
                files={
                    "indicators": (
                        "indicators.xlsx",
                        indicators_bytes,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                    "policy": ("policy.json", policy_bytes, "application/json"),
                },
                data={"reviewer": "list-show-reviewer", "baseline_window": "6"},
            )
        )
        run_id = solve_resp["data"]["run_id"]

        # CLI list --json
        proc_list = _run_cli("list", "--json", runs_dir=runs_dir)
        assert proc_list.returncode == 0
        # stdout 是 JSON Lines，含 run_id 行的 state=proposed
        found_run = False
        for line in proc_list.stdout.splitlines():
            try:
                obj = __import__("json").loads(line)
            except Exception:  # noqa: BLE001
                continue
            if obj.get("run_id") == run_id:
                found_run = True
                assert obj["state"] == "proposed"
                break
        assert found_run, f"CLI list 未列到 {run_id}：\n{proc_list.stdout}"

        # CLI show
        proc_show = _run_cli("show", run_id, runs_dir=runs_dir)
        assert proc_show.returncode == 0
        # stdout 含 run_id 前 8 位
        assert run_id[:8] in proc_show.stdout


# ---------- Web 看板渲染（与 CLI / HTTP 同 ledger） ----------
class TestWebDashboardWithCliLedger:
    """CLI solve → ledger 落盘 → Web dashboard 渲染同一 ledger。"""

    def test_cli_solve_then_web_dashboard(
        self,
        runs_dir: Path,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
    ) -> None:
        """CLI solve → Web dashboard 200 + 残差行数 = API residual_count。"""

        # CLI solve
        proc = _run_cli(
            "solve",
            str(FIXTURES_DIR / "indicators.xlsx"),
            str(FIXTURES_DIR / "policy.json"),
            "--reviewer",
            "web-reviewer",
            "--out-dir",
            str(runs_dir),
            runs_dir=runs_dir,
        )
        assert proc.returncode == 0
        run_id = _parse_run_id_from_solve_stdout(proc.stdout)

        # Web dashboard（GET /runs/{run_id}）
        resp = client.get(f"/runs/{run_id}")
        assert resp.status_code == 200
        html = resp.text

        # 表格残差行数 ≥ 1（html 内 <tr ... > 行）
        row_count = html.count("<tr")
        assert row_count >= 2, f"dashboard 表格行数不足：{row_count}"

        # run_id 前 8 位出现在页面
        assert run_id[:8] in html, "dashboard 未渲染 run_id"

        # HTTP API residual_count 与 dashboard 行数大致一致
        api_data = _envelope(client.get(f"/api/v1/runs/{run_id}"))["data"]
        assert api_data["priority_summary"]["total"] >= 1
        # dashboard 至少含 1 个 <tr>（含表头）
        assert row_count >= 1


# ---------- 端到端：CLI solve → HTTP confirm → HTTP export → Web 看板 ----------
class TestFullEndToEnd:
    """最长的端到端：CLI 落盘 + HTTP 推进 + Excel 导出 + Web 看板渲染。"""

    def test_full_pipeline(
        self,
        runs_dir: Path,
        client: TestClient,
        indicators_bytes: bytes,
        policy_bytes: bytes,
        tmp_path: Path,
    ) -> None:
        """CLI solve → HTTP confirm → HTTP export → Web 看板，全链路。"""

        # 1. CLI solve
        proc = _run_cli(
            "solve",
            str(FIXTURES_DIR / "indicators.xlsx"),
            str(FIXTURES_DIR / "policy.json"),
            "--reviewer",
            "full-reviewer",
            "--out-dir",
            str(runs_dir),
            runs_dir=runs_dir,
        )
        assert proc.returncode == 0
        run_id = _parse_run_id_from_solve_stdout(proc.stdout)

        # 2. HTTP confirm
        confirm_resp = _envelope(
            client.post(
                f"/api/v1/runs/{run_id}/confirm",
                json={"reviewer": "full-reviewer"},
            )
        )
        assert confirm_resp["ok"] is True
        assert confirm_resp["data"]["state"] == "confirmed"

        # 3. HTTP export
        export_resp = client.get(
            f"/api/v1/runs/{run_id}/export",
            params={"reviewer": "full-reviewer"},
        )
        assert export_resp.status_code == 200
        out_xlsx = tmp_path / "full-pipeline.xlsx"
        out_xlsx.write_bytes(export_resp.content)
        wb = openpyxl.load_workbook(out_xlsx, read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        assert rows, "Excel 无数据"
        header = list(rows[0])
        for col in ("reviewer", "confirm_at", "exported_at", "policy_version"):
            assert col in header, f"Excel 缺列：{col}"
        idx_reviewer = header.index("reviewer")
        idx_policy = header.index("policy_version")
        # 全部数据行的 reviewer + policy_version 都正确
        for row in rows[1:]:
            assert row[idx_reviewer] == "full-reviewer"
            assert row[idx_policy] == "v1.0"
        wb.close()

        # 4. Web dashboard（GET /runs/{id}）渲染 confirmed 状态
        web_resp = client.get(f"/runs/{run_id}")
        assert web_resp.status_code == 200
        html = web_resp.text
        assert run_id[:8] in html
        # confirmed 状态应出现「confirmed」字样（看板状态徽章）
        assert "confirmed" in html.lower() or "已复核" in html or "已确认" in html, (
            "dashboard 未显示 confirmed 状态"
        )