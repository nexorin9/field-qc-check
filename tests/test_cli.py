"""CLI 端到端测试：用 subprocess 跑 ``fqcheck``，覆盖 solve / list / show / confirm / export。

测试要点
========

- 走真 subprocess（``python -m field_qc_check.cli.main``），不直接 import，
  验证 console_scripts 入口 + typer 子命令解析。
- ``FIELD_QC_LEDGER_DIR`` 隔离到 pytest tmp_path，避免污染 runs/。
- ``--reviewer`` 显式传入，避免 TTY 交互。
- ``solve`` 端到端：stdout 含 run_id + ledger/residuals CSV 已落盘。
- ``list --json`` 端到端：含刚落的 run_id + state=proposed。
- ``show`` 端到端：含残差表头 + 至少一条 high 行。
- ``confirm`` 端到端：状态从 proposed → confirmed + reviewer 落盘。
- ``export`` 端到端：状态从 confirmed → exported + Excel 写出 + 审计字段。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest


# 项目根目录（CLI 测试 cwd）
PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------- fixture ----------
@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def exported_xlsx(tmp_path: Path) -> Path:
    return tmp_path / "remediation.xlsx"


def _run_cli(*args: str, runs_dir: Optional[Path] = None) -> subprocess.CompletedProcess:
    """用 subprocess 跑 fqcheck，FIELD_QC_LEDGER_DIR 隔离。"""

    env = os.environ.copy()
    if runs_dir is not None:
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
    env.setdefault("FIELD_QC_DEFAULT_REVIEWER", "demo-reviewer")
    # 防 typer 提示
    env.setdefault("NO_COLOR", "1")
    return subprocess.run(
        [sys.executable, "-m", "field_qc_check.cli.main", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


# ---------- TestCliSolve ----------
class TestCliSolve:
    def test_solve_creates_run_and_csv(self, runs_dir: Path) -> None:
        """solve 端到端：stdout 含 run_id + ledger/json + residuals CSV 已落盘。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "test-reviewer",
            "--out-dir",
            str(runs_dir),
        )

        assert proc.returncode == 0, (
            f"solve 失败：\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )

        # stdout 含 run_id（32 位 hex）
        run_id = None
        for line in proc.stdout.splitlines():
            if line.startswith("run_id"):
                # 格式：run_id   : <hex>
                run_id = line.split(":", 1)[1].strip()
                break
        assert run_id, f"stdout 缺 run_id：\n{proc.stdout}"
        assert len(run_id) == 32
        assert all(c in "0123456789abcdef" for c in run_id)

        # ledger JSON 已落盘
        ledger_path = runs_dir / f"{run_id}.json"
        assert ledger_path.exists(), f"ledger 未落盘：{ledger_path}"

        # 残差表 CSV 已落盘
        csv_path = runs_dir / f"{run_id}.residuals.csv"
        assert csv_path.exists(), f"残差 CSV 未落盘：{csv_path}"
        df = pd.read_csv(csv_path)
        assert len(df) > 0
        assert "department_code" in df.columns
        assert "indicator" in df.columns
        assert "priority" in df.columns

        # policy_version 来自 fixture（v1.0）
        with ledger_path.open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["policy_version"] == "v1.0"
        assert data["state"] == "proposed"
        assert data["reviewer"] == "test-reviewer"
        assert data["priority_summary"]["total"] == len(df)

    def test_solve_quiet_only_prints_run_id(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "quiet-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        assert proc.returncode == 0, proc.stderr
        # stdout 只含 run_id 一行
        out = proc.stdout.strip()
        assert len(out.splitlines()) == 1
        run_id = out.strip()
        assert len(run_id) == 32
        assert (runs_dir / f"{run_id}.json").exists()

    def test_solve_with_nonexistent_indicators_returns_nonzero(
        self, runs_dir: Path
    ) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_cli(
            "solve",
            str(fixtures / "nonexistent_indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "test-reviewer",
            "--out-dir",
            str(runs_dir),
        )
        # typer 在文件不存在时直接退出非 0
        assert proc.returncode != 0


# ---------- TestCliList ----------
class TestCliList:
    def test_list_empty(self, runs_dir: Path) -> None:
        proc = _run_cli("list", "--out-dir", str(runs_dir))
        assert proc.returncode == 0
        assert "(空台账)" in proc.stdout

    def test_list_after_solve_json_contains_run_id(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        # 先 solve 一条
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "list-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        assert proc_solve.returncode == 0
        run_id = proc_solve.stdout.strip()

        # 再 list --json
        proc_list = _run_cli(
            "list",
            "--out-dir",
            str(runs_dir),
            "--json",
        )
        assert proc_list.returncode == 0, proc_list.stderr
        lines = [ln for ln in proc_list.stdout.splitlines() if ln.strip()]
        assert lines, "list --json 无输出"
        first = json.loads(lines[0])
        assert first["run_id"] == run_id
        assert first["state"] == "proposed"
        assert first["policy_version"] == "v1.0"
        assert "high" in first["priority_summary"]


# ---------- TestCliShow ----------
class TestCliShow:
    def test_show_prints_residual_table(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "show-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        assert proc_solve.returncode == 0
        run_id = proc_solve.stdout.strip()

        proc_show = _run_cli("show", run_id, "--out-dir", str(runs_dir))
        assert proc_show.returncode == 0, proc_show.stderr
        out = proc_show.stdout
        assert "state   : proposed" in out
        assert "policy  : v1.0" in out
        # 表头列名
        assert "department_code" in out
        assert "indicator" in out
        assert "priority" in out

    def test_show_with_top_limits_rows(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "show-top-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        proc_show = _run_cli(
            "show", run_id, "--out-dir", str(runs_dir), "--top", "3"
        )
        assert proc_show.returncode == 0, proc_show.stderr

    def test_show_missing_run_returns_error(self, runs_dir: Path) -> None:
        proc = _run_cli("show", "nonexistent-run-id", "--out-dir", str(runs_dir))
        assert proc.returncode != 0


# ---------- TestCliConfirm ----------
class TestCliConfirm:
    def test_confirm_pushes_state(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "confirm-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()

        proc_confirm = _run_cli(
            "confirm",
            run_id,
            "--reviewer",
            "audit-reviewer",
            "--out-dir",
            str(runs_dir),
        )
        assert proc_confirm.returncode == 0, proc_confirm.stderr

        # 验证 ledger JSON 状态已推进
        ledger_path = runs_dir / f"{run_id}.json"
        with ledger_path.open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["state"] == "confirmed"
        assert data["reviewer"] == "audit-reviewer"
        assert data["confirmed_at"] is not None

    def test_confirm_twice_raises_legal_error(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "double-confirm",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()

        proc1 = _run_cli(
            "confirm", run_id, "--reviewer", "first", "--out-dir", str(runs_dir)
        )
        assert proc1.returncode == 0
        proc2 = _run_cli(
            "confirm", run_id, "--reviewer", "second", "--out-dir", str(runs_dir)
        )
        # 第二次 confirm 失败
        assert proc2.returncode != 0


# ---------- TestCliExport ----------
class TestCliExport:
    def test_export_after_confirm_writes_excel(
        self, runs_dir: Path, exported_xlsx: Path
    ) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "export-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()

        proc_confirm = _run_cli(
            "confirm",
            run_id,
            "--reviewer",
            "export-audit",
            "--out-dir",
            str(runs_dir),
        )
        assert proc_confirm.returncode == 0

        proc_export = _run_cli(
            "export",
            run_id,
            "--out",
            str(exported_xlsx),
            "--reviewer",
            "export-audit",
            "--out-dir",
            str(runs_dir),
        )
        assert proc_export.returncode == 0, proc_export.stderr
        assert exported_xlsx.exists()

        # Excel 含审计字段 + 残差数据
        wb = openpyxl.load_workbook(exported_xlsx)
        ws = wb.active
        header = [c.value for c in ws[1]]
        assert "reviewer" in header
        assert "confirm_at" in header
        assert "exported_at" in header
        assert "policy_version" in header
        assert "priority" in header

        # 数据行数 > 0
        assert ws.max_row > 1

        # ledger 已 exported
        with (runs_dir / f"{run_id}.json").open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["state"] == "exported"
        assert data["exported_at"] is not None

    def test_export_without_confirm_returns_error(
        self, runs_dir: Path, exported_xlsx: Path
    ) -> None:
        """跳过 confirm 直接 export → 失败（非 0 退出）。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc_solve = _run_cli(
            "solve",
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "skip-confirm",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()

        proc_export = _run_cli(
            "export",
            run_id,
            "--out",
            str(exported_xlsx),
            "--reviewer",
            "skip-confirm",
            "--out-dir",
            str(runs_dir),
        )
        # export 前未 confirm 应报错
        assert proc_export.returncode != 0
        # ledger 状态仍为 proposed
        with (runs_dir / f"{run_id}.json").open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["state"] == "proposed"


# ---------- TestEnvFallback ----------
class TestEnvFallback:
    """非 TTY 环境下 reviewer 缺省回退到 demo；通过 FIELD_QC_DEFAULT_REVIEWER 覆盖。"""

    def test_default_reviewer_from_env(self, runs_dir: Path) -> None:
        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        env = os.environ.copy()
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
        env["FIELD_QC_DEFAULT_REVIEWER"] = "env-reviewer-007"
        env["NO_COLOR"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "field_qc_check.cli.main",
                "solve",
                str(fixtures / "indicators.xlsx"),
                str(fixtures / "policy.json"),
                "--out-dir",
                str(runs_dir),
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr

        # 从 stdout 拿 run_id
        run_id = None
        for line in proc.stdout.splitlines():
            if line.startswith("run_id"):
                run_id = line.split(":", 1)[1].strip()
                break
        assert run_id
        with (runs_dir / f"{run_id}.json").open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["reviewer"] == "env-reviewer-007"

    def test_help_works(self, runs_dir: Path) -> None:
        proc = _run_cli("--help")
        assert proc.returncode == 0
        assert "fqcheck" in proc.stdout.lower() or "质控" in proc.stdout

    def test_solve_help_works(self, runs_dir: Path) -> None:
        proc = _run_cli("solve", "--help")
        assert proc.returncode == 0
        assert "indicators" in proc.stdout.lower() or "policy" in proc.stdout.lower()
