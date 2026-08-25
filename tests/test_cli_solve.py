"""CLI ``solve`` 子命令独立测试（task 22）。

测试要点
========

- 走真 subprocess（``python -m field_qc_check.cli.main solve ...``），不直接
  import，验证 console_scripts 入口 + typer 子命令解析 + solve_cmd.run_solve 主路径。
- ``FIELD_QC_LEDGER_DIR`` 隔离到 pytest tmp_path，避免污染 runs/。
- ``--reviewer`` 显式传入；缺省 + 非 TTY → 报错退出（exit code 2）。
- solve 端到端：stdout 含 run_id + ledger JSON + residuals CSV 已落盘。
- baseline + weight 模块被 solve_cmd 调用，结果含 ``baseline_fallback_keys`` 元数据。
- quiet 模式仅输出 run_id（供脚本管道）。

参考来源（仅作模式证据）：
- 源仓库的「输入 → 主函数 → 输出」主路径 → 本测试的「fixture → solve → 落盘」端到端
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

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


def _run_solve(*args: str, runs_dir: Optional[Path] = None, env_extra: Optional[dict] = None) -> subprocess.CompletedProcess:
    """用 subprocess 跑 ``fqcheck solve``，FIELD_QC_LEDGER_DIR 隔离到 tmp_path。"""

    env = os.environ.copy()
    if runs_dir is not None:
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
    env.setdefault("FIELD_QC_DEFAULT_REVIEWER", "ci-reviewer")
    env.setdefault("NO_COLOR", "1")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "field_qc_check.cli.main", "solve", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


# ---------- TestCliSolveBasic ----------
class TestCliSolveBasic:
    """solve 子命令端到端基础测试。"""

    def test_solve_creates_run_and_csv(self, runs_dir: Path) -> None:
        """solve 端到端：stdout 含 run_id + ledger + residuals CSV 已落盘。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "solve-reviewer",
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
        assert data["reviewer"] == "solve-reviewer"

    def test_solve_quiet_only_prints_run_id(self, runs_dir: Path) -> None:
        """--quiet 模式仅输出 run_id，便于脚本管道。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "quiet-reviewer",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        assert proc.returncode == 0, proc.stderr
        out = proc.stdout.strip()
        assert len(out.splitlines()) == 1
        run_id = out.strip()
        assert len(run_id) == 32
        assert (runs_dir / f"{run_id}.json").exists()

    def test_solve_with_nonexistent_indicators_returns_nonzero(
        self, runs_dir: Path
    ) -> None:
        """不存在的 Excel → 非 0 退出（typer 自动校验）。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "nonexistent_indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "test-reviewer",
            "--out-dir",
            str(runs_dir),
        )
        assert proc.returncode != 0


# ---------- TestCliSolveReviewerPolicy ----------
class TestCliSolveReviewerPolicy:
    """reviewer 严格策略：缺省 + 非 TTY → exit code 2。"""

    def test_reviewer_required_when_stdin_not_tty(self, runs_dir: Path) -> None:
        """非 TTY + 缺省 reviewer + 无环境变量 → exit code 2。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        env = os.environ.copy()
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
        # 故意不设 FIELD_QC_DEFAULT_REVIEWER
        env.pop("FIELD_QC_DEFAULT_REVIEWER", None)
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
        # 缺 reviewer → 报错退出 code 2
        assert proc.returncode == 2, (
            f"预期 exit code 2，实际 {proc.returncode}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        assert "reviewer" in proc.stderr.lower()

    def test_reviewer_from_env_var(self, runs_dir: Path) -> None:
        """FIELD_QC_DEFAULT_REVIEWER 环境变量兜底 reviewer 缺省。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--out-dir",
            str(runs_dir),
            env_extra={"FIELD_QC_DEFAULT_REVIEWER": "env-reviewer-007"},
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


# ---------- TestCliSolvePrioritySummary ----------
class TestCliSolvePrioritySummary:
    """solve 输出含 priority 摘要 + baseline + weight 模块元数据。"""

    def test_priority_summary_in_stdout(self, runs_dir: Path) -> None:
        """stdout 含 high/med/low 优先级计数摘要。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "summary-reviewer",
            "--out-dir",
            str(runs_dir),
        )
        assert proc.returncode == 0, proc.stderr
        out = proc.stdout
        # 必须含 priority 摘要字段
        assert "summary" in out.lower()
        # 含 fitted 元数据
        assert "fitted" in out.lower()
        assert "nfev" in out.lower()
        # 含 baseline_fallback 元数据（task 22 整合 baseline 模块的产物）
        assert "baseline_fallback" in out.lower()

    def test_solver_meta_in_ledger(self, runs_dir: Path) -> None:
        """ledger meta 字段含 baseline_fallback_keys 计数。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "meta-reviewer",
            "--out-dir",
            str(runs_dir),
        )
        assert proc.returncode == 0
        run_id = None
        for line in proc.stdout.splitlines():
            if line.startswith("run_id"):
                run_id = line.split(":", 1)[1].strip()
                break
        with (runs_dir / f"{run_id}.json").open(encoding="utf-8") as f:
            data = json.load(f)

        # meta 字段含 baseline_fallback_keys
        meta = data.get("meta", {}) or {}
        assert "baseline_fallback_keys" in meta
        assert isinstance(meta["baseline_fallback_keys"], int)
        assert meta["baseline_fallback_keys"] >= 0


# ---------- TestCliSolveBaselineWindow ----------
class TestCliSolveBaselineWindow:
    """--baseline-window 参数生效。"""

    def test_baseline_window_3(self, runs_dir: Path) -> None:
        """--baseline-window 3 端到端可跑通。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "bw3-reviewer",
            "--out-dir",
            str(runs_dir),
            "--baseline-window",
            "3",
        )
        assert proc.returncode == 0, proc.stderr

        run_id = None
        for line in proc.stdout.splitlines():
            if line.startswith("run_id"):
                run_id = line.split(":", 1)[1].strip()
                break
        assert run_id

    def test_baseline_window_invalid_returns_error(self, runs_dir: Path) -> None:
        """--baseline-window 0 → typer 范围校验报错。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        proc = _run_solve(
            str(fixtures / "indicators.xlsx"),
            str(fixtures / "policy.json"),
            "--reviewer",
            "bw0-reviewer",
            "--out-dir",
            str(runs_dir),
            "--baseline-window",
            "0",
        )
        # typer min=1 校验：非 0 退出
        assert proc.returncode != 0


# ---------- TestCliSolveIdempotency ----------
class TestCliSolveIdempotency:
    """同一 Excel + policy 两次 solve → 独立 run_id（不因 problem_hash 冲突拒覆盖）。"""

    def test_two_solves_create_independent_runs(self, runs_dir: Path) -> None:
        """同 fixture 跑两次 → 两个独立 run + ledger（用户期望显式 save_run）。"""

        fixtures = PROJECT_ROOT / "tests" / "fixtures"
        run_ids = []
        for reviewer in ("first-reviewer", "second-reviewer"):
            proc = _run_solve(
                str(fixtures / "indicators.xlsx"),
                str(fixtures / "policy.json"),
                "--reviewer",
                reviewer,
                "--out-dir",
                str(runs_dir),
                "--quiet",
            )
            assert proc.returncode == 0
            run_ids.append(proc.stdout.strip())

        assert run_ids[0] != run_ids[1]  # 时间戳不同，run_id 不同
        assert (runs_dir / f"{run_ids[0]}.json").exists()
        assert (runs_dir / f"{run_ids[1]}.json").exists()
