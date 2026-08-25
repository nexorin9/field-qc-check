"""CLI 子命令模块单元 + subprocess 测试（task 23 拆分）。

测试覆盖
========

``list_cmd / show_cmd / confirm_cmd / export_cmd`` 四个独立模块：

- ``list_cmd.run_list`` + ``render_table`` / ``render_json_lines`` —
  空台账 / 单条 / 多条 / 字段映射 / JSON 行格式；
- ``show_cmd.run_show`` — metadata 字段 / summary 重算（不依赖 ledger 缓存）/
  top 截断 + truncated 标记 / 不存在 run 报错；
- ``confirm_cmd.run_confirm`` — 状态推进 + reviewer 必填 + 非法跳转；
- ``export_cmd.run_export`` — 写 Excel + 审计字段（reviewer + confirm_at +
  exported_at）+ 列序稳定 + priority 摘要。

subprocess 端到端：

- ``fqcheck list`` 在 fixture solve 之后含 run_id + state=proposed；
- ``fqcheck show`` 输出含 header + 残差表；
- ``fqcheck confirm`` 推状态；
- ``fqcheck export`` 写 Excel 含审计字段。

所有 runs_dir 用 ``tmp_path`` 隔离，不污染默认 runs/。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import openpyxl
import pandas as pd
import pytest

from field_qc_check.cli.confirm_cmd import resolve_reviewer, run_confirm
from field_qc_check.cli.export_cmd import (
    EXPORT_TABLE_COLUMNS,
    run_export,
)
from field_qc_check.cli.list_cmd import (
    ListView,
    render_json_lines,
    render_table,
    run_list,
)
from field_qc_check.cli.show_cmd import (
    ShowView,
    render_show,
    run_show,
)
from field_qc_check.cli.solve_cmd import run_solve
from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    ReviewerRequiredError,
)


# ---------- 路径常量 ----------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = PROJECT_ROOT / "tests" / "fixtures"
INDICATORS = FIXTURES / "indicators.xlsx"
POLICY = FIXTURES / "policy.json"


# ---------- fixture ----------
@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def seeded_run(runs_dir: Path) -> str:
    """跑一次 solve，落一条 run，返回 run_id。"""

    result = run_solve(
        INDICATORS,
        POLICY,
        runs_dir=runs_dir,
        reviewer="seed-reviewer",
        baseline_window=6,
        quiet=True,
    )
    return result.run_id


def _run_cli(*args: str, runs_dir: Optional[Path] = None) -> subprocess.CompletedProcess:
    """subprocess 跑 fqcheck，FIELD_QC_LEDGER_DIR 隔离。"""

    env = os.environ.copy()
    if runs_dir is not None:
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
    env.setdefault("FIELD_QC_DEFAULT_REVIEWER", "subcmd-reviewer")
    env.setdefault("NO_COLOR", "1")
    return subprocess.run(
        [sys.executable, "-m", "field_qc_check.cli.main", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


# ============================================================
# list_cmd
# ============================================================
class TestListCmdModule:
    """``cli/list_cmd.py`` 单元测试。"""

    def test_run_list_empty_when_dir_missing(self, tmp_path: Path) -> None:
        missing = tmp_path / "does-not-exist"
        view = run_list(missing)
        assert view.empty is True
        assert view.rows == []
        assert view.runs_dir == missing

    def test_run_list_empty_when_dir_empty(self, runs_dir: Path) -> None:
        view = run_list(runs_dir)
        assert view.empty is True
        assert view.rows == []

    def test_run_list_returns_record_rows_after_solve(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_list(runs_dir)
        assert view.empty is False
        assert len(view.rows) == 1
        row = view.rows[0]
        assert row.run_id == seeded_run
        assert row.state == "proposed"
        assert row.policy_version == "v1.0"
        assert row.reviewer == "seed-reviewer"
        assert row.high + row.med + row.low > 0  # 至少有一条残差行

    def test_run_list_limit_caps_rows(self, runs_dir: Path) -> None:
        # 跑 3 条 run
        for i in range(3):
            run_solve(
                INDICATORS,
                POLICY,
                runs_dir=runs_dir,
                reviewer=f"r{i}",
                baseline_window=6,
                quiet=True,
            )
        view_all = run_list(runs_dir)
        assert len(view_all.rows) == 3
        view_limited = run_list(runs_dir, limit=2)
        assert len(view_limited.rows) == 2

    def test_render_table_empty(self) -> None:
        view = ListView(runs_dir=Path("/tmp/empty"), rows=[], empty=True)
        assert render_table(view) == "(空台账)"

    def test_render_table_has_headers_and_dashes(self, runs_dir: Path, seeded_run: str) -> None:
        view = run_list(runs_dir)
        text = render_table(view)
        assert "run_id" in text
        assert "state" in text
        assert "policy" in text
        assert "reviewer" in text
        assert "high/med/low" in text
        assert "-" * 50 in text  # 分隔线
        assert seeded_run in text
        assert "proposed" in text

    def test_render_json_lines_empty(self) -> None:
        view = ListView(runs_dir=Path("/tmp/empty"), rows=[], empty=True)
        assert render_json_lines(view) == ""

    def test_render_json_lines_one_per_row(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_list(runs_dir)
        lines = render_json_lines(view).splitlines()
        assert len(lines) == 1
        rec = json.loads(lines[0])
        assert rec["run_id"] == seeded_run
        assert rec["state"] == "proposed"
        assert rec["policy_version"] == "v1.0"
        assert rec["priority_summary"]["high"] >= 0
        assert "created_at" in rec

    def test_view_to_dict_round_trip(self, runs_dir: Path, seeded_run: str) -> None:
        view = run_list(runs_dir)
        d = view.to_dict()
        assert d["empty"] is False
        assert len(d["rows"]) == 1
        assert d["rows"][0]["run_id"] == seeded_run


# ============================================================
# show_cmd
# ============================================================
class TestShowCmdModule:
    """``cli/show_cmd.py`` 单元测试。"""

    def test_run_show_metadata(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run)
        assert view.run_id == seeded_run
        assert view.state == "proposed"
        assert view.policy_version == "v1.0"
        assert view.reviewer == "seed-reviewer"
        assert view.problem_hash != ""
        assert view.created_at != ""
        assert view.confirmed_at is None
        assert view.exported_at is None
        assert view.summary.total > 0

    def test_run_show_residuals_have_all_columns(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run)
        assert len(view.residuals) == view.summary.total
        for row in view.residuals:
            assert row.department_code is not None
            assert row.disease_icd10 is not None
            assert row.month is not None
            assert row.indicator is not None
            # priority 已被 rank_many 打齐（ledger 落盘）
            assert row.priority in ("high", "med", "low")

    def test_run_show_top_truncates(self, runs_dir: Path, seeded_run: str) -> None:
        view_full = run_show(runs_dir, seeded_run)
        view_top3 = run_show(runs_dir, seeded_run, top=3)
        assert view_top3.top_applied == 3
        assert view_top3.truncated is True
        assert len(view_top3.residuals) == 3
        assert len(view_full.residuals) > 3

    def test_run_show_top_zero_means_all(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run, top=0)
        # top=0 走默认（不应用 top）
        assert view.top_applied is None
        assert view.truncated is False

    def test_run_show_missing_run_raises(self, runs_dir: Path) -> None:
        with pytest.raises(FileNotFoundError):
            run_show(runs_dir, "no-such-run-id")

    def test_render_show_contains_header_and_table(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run)
        text = render_show(view)
        assert f"run_id  : {seeded_run}" in text
        assert "state   : proposed" in text
        assert "policy  : v1.0" in text
        assert "summary" in text
        assert "department_code" in text
        assert "indicator" in text
        assert "priority" in text

    def test_render_show_truncation_note(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run, top=2)
        text = render_show(view)
        assert "(已截断" in text
        assert "2" in text

    def test_summary_matches_residuals(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        view = run_show(runs_dir, seeded_run)
        # summary.counts 应该与 residuals 列表手数一致
        from collections import Counter

        counts = Counter(r.priority for r in view.residuals)
        assert counts.get("high", 0) == view.summary.counts.get("high", 0)
        assert counts.get("med", 0) == view.summary.counts.get("med", 0)
        assert counts.get("low", 0) == view.summary.counts.get("low", 0)


# ============================================================
# confirm_cmd
# ============================================================
class TestConfirmCmdModule:
    """``cli/confirm_cmd.py`` 单元测试。"""

    def test_run_confirm_pushes_state(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        record = run_confirm(runs_dir, seeded_run, "audit-A")
        assert record.run_id == seeded_run
        assert record.state == "confirmed"
        assert record.reviewer == "audit-A"
        assert record.confirmed_at is not None
        assert record.exported_at is None

    def test_run_confirm_missing_run(self, runs_dir: Path) -> None:
        with pytest.raises(FileNotFoundError):
            run_confirm(runs_dir, "no-such", "reviewer")

    def test_run_confirm_empty_reviewer_raises(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        with pytest.raises(ReviewerRequiredError):
            run_confirm(runs_dir, seeded_run, "")
        with pytest.raises(ReviewerRequiredError):
            run_confirm(runs_dir, seeded_run, "   ")
        with pytest.raises(ReviewerRequiredError):
            run_confirm(runs_dir, seeded_run, None)  # type: ignore[arg-type]

    def test_run_confirm_twice_raises(
        self, runs_dir: Path, seeded_run: str
    ) -> None:
        run_confirm(runs_dir, seeded_run, "first")
        with pytest.raises(InvalidTransition):
            run_confirm(runs_dir, seeded_run, "second")

    def test_resolve_reviewer_from_explicit(self) -> None:
        assert resolve_reviewer("alice") == "alice"

    def test_resolve_reviewer_strips_whitespace(self) -> None:
        assert resolve_reviewer("  bob  ") == "bob"

    def test_resolve_reviewer_from_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("FIELD_QC_DEFAULT_REVIEWER", "env-person")
        assert resolve_reviewer(None) == "env-person"
        assert resolve_reviewer("") == "env-person"

    def test_resolve_reviewer_non_tty_missing_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("FIELD_QC_DEFAULT_REVIEWER", raising=False)
        # 非 TTY（CI / 测试）→ 严格模式报错
        with pytest.raises(ReviewerRequiredError):
            resolve_reviewer(None)
        with pytest.raises(ReviewerRequiredError):
            resolve_reviewer("   ")


# ============================================================
# export_cmd
# ============================================================
class TestExportCmdModule:
    """``cli/export_cmd.py`` 单元测试。"""

    def test_run_export_writes_excel(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        # 先 confirm
        run_confirm(runs_dir, seeded_run, "audit-pre-export")
        xlsx = tmp_path / "remediation.xlsx"
        result = run_export(
            runs_dir, seeded_run, reviewer="audit-export", out_path=xlsx
        )
        assert xlsx.exists()
        assert result.record.run_id == seeded_run
        assert result.record.state == "exported"
        assert result.record.exported_at is not None
        assert result.n_rows > 0
        assert result.xlsx_path == xlsx

    def test_run_export_without_confirm_raises(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        xlsx = tmp_path / "remediation.xlsx"
        with pytest.raises(InvalidTransition):
            run_export(
                runs_dir, seeded_run, reviewer="skipper", out_path=xlsx
            )
        assert not xlsx.exists()

    def test_run_export_excel_audit_columns(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        run_confirm(runs_dir, seeded_run, "audit-cols")
        xlsx = tmp_path / "remediation.xlsx"
        run_export(
            runs_dir, seeded_run, reviewer="audit-cols", out_path=xlsx
        )
        wb = openpyxl.load_workbook(xlsx)
        ws = wb.active
        header = [c.value for c in ws[1]]
        # 14 残差 + 3 审计
        assert len(header) == len(EXPORT_TABLE_COLUMNS)
        for col in EXPORT_TABLE_COLUMNS:
            assert col in header
        # 数据行：所有行的 reviewer / confirm_at / exported_at 都填了
        expected_data_rows = ws.max_row - 1
        data_rows = list(ws.iter_rows(min_row=2, values_only=True))
        assert len(data_rows) == expected_data_rows
        for row in data_rows:
            row_dict = dict(zip(header, row))
            assert row_dict["reviewer"] == "audit-cols"
            assert row_dict["confirm_at"]  # 非空
            assert row_dict["exported_at"]  # 非空
            assert row_dict["policy_version"] == "v1.0"

    def test_run_export_priority_summary(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        run_confirm(runs_dir, seeded_run, "summary")
        xlsx = tmp_path / "remediation.xlsx"
        result = run_export(
            runs_dir, seeded_run, reviewer="summary", out_path=xlsx
        )
        assert result.n_high + result.n_med + result.n_low == result.n_rows

    def test_run_export_already_exported_raises_immutable(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        run_confirm(runs_dir, seeded_run, "first")
        xlsx1 = tmp_path / "first.xlsx"
        run_export(
            runs_dir, seeded_run, reviewer="first", out_path=xlsx1
        )
        # terminal 后再 export → ImmutableRecordError
        xlsx2 = tmp_path / "second.xlsx"
        with pytest.raises(ImmutableRecordError):
            run_export(
                runs_dir, seeded_run, reviewer="second", out_path=xlsx2
            )

    def test_run_export_empty_reviewer_raises(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        run_confirm(runs_dir, seeded_run, "pre")
        xlsx = tmp_path / "x.xlsx"
        with pytest.raises(ReviewerRequiredError):
            run_export(
                runs_dir, seeded_run, reviewer="", out_path=xlsx
            )

    def test_run_export_creates_parent_dirs(
        self, runs_dir: Path, seeded_run: str, tmp_path: Path
    ) -> None:
        run_confirm(runs_dir, seeded_run, "dirs")
        nested = tmp_path / "deep" / "nested" / "out.xlsx"
        result = run_export(
            runs_dir, seeded_run, reviewer="dirs", out_path=nested
        )
        assert nested.exists()
        assert result.xlsx_path == nested


def result_row_count(xlsx_path: Path) -> int:
    """helper：Excel 数据行数（不含表头）。"""

    wb = openpyxl.load_workbook(xlsx_path)
    return wb.active.max_row - 1


# ============================================================
# subprocess 端到端（验证 main.py wrapper 集成）
# ============================================================
class TestCliSubcommandsSubprocess:
    """subprocess 跑 fqcheck，验证 wrapper 集成。"""

    def test_list_after_solve(self, runs_dir: Path) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "list-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        assert proc_solve.returncode == 0
        run_id = proc_solve.stdout.strip()

        proc_list = _run_cli(
            "list", "--out-dir", str(runs_dir), "--json"
        )
        assert proc_list.returncode == 0
        first = json.loads(proc_list.stdout.splitlines()[0])
        assert first["run_id"] == run_id
        assert first["state"] == "proposed"
        assert first["policy_version"] == "v1.0"

    def test_show_after_solve(self, runs_dir: Path) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "show-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()

        proc_show = _run_cli(
            "show", run_id, "--out-dir", str(runs_dir)
        )
        assert proc_show.returncode == 0, proc_show.stderr
        out = proc_show.stdout
        assert "state   : proposed" in out
        assert "policy  : v1.0" in out
        assert "summary" in out
        assert "department_code" in out

    def test_show_with_top(self, runs_dir: Path) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "show-top-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        proc = _run_cli(
            "show", run_id, "--out-dir", str(runs_dir), "--top", "5"
        )
        assert proc.returncode == 0, proc.stderr
        assert "(已截断" in proc.stdout

    def test_show_missing_run_exits_nonzero(self, runs_dir: Path) -> None:
        proc = _run_cli(
            "show", "no-such-run", "--out-dir", str(runs_dir)
        )
        assert proc.returncode != 0

    def test_confirm_after_solve(self, runs_dir: Path) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "confirm-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        proc = _run_cli(
            "confirm",
            run_id,
            "--reviewer",
            "audit-sub",
            "--out-dir",
            str(runs_dir),
        )
        assert proc.returncode == 0, proc.stderr
        assert "state   : confirmed" in proc.stdout
        assert "audit-sub" in proc.stdout

    def test_confirm_missing_reviewer_exits_2(
        self, runs_dir: Path
    ) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "missing",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        # 显式 unset 环境变量，避免兜底
        env = os.environ.copy()
        env["FIELD_QC_LEDGER_DIR"] = str(runs_dir)
        env.pop("FIELD_QC_DEFAULT_REVIEWER", None)
        env["NO_COLOR"] = "1"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "field_qc_check.cli.main",
                "confirm",
                run_id,
                "--out-dir",
                str(runs_dir),
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        # 非 TTY 缺 reviewer → 严格模式 exit 2
        assert proc.returncode == 2

    def test_export_after_confirm(
        self, runs_dir: Path, tmp_path: Path
    ) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "export-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        proc_confirm = _run_cli(
            "confirm",
            run_id,
            "--reviewer",
            "export-sub",
            "--out-dir",
            str(runs_dir),
        )
        assert proc_confirm.returncode == 0

        xlsx = tmp_path / "sub-export.xlsx"
        proc_export = _run_cli(
            "export",
            run_id,
            "--out",
            str(xlsx),
            "--reviewer",
            "export-sub",
            "--out-dir",
            str(runs_dir),
        )
        assert proc_export.returncode == 0, proc_export.stderr
        assert xlsx.exists()

        # Excel 含审计字段
        wb = openpyxl.load_workbook(xlsx)
        ws = wb.active
        header = [c.value for c in ws[1]]
        assert "reviewer" in header
        assert "confirm_at" in header
        assert "exported_at" in header
        assert "policy_version" in header
        assert ws.max_row > 1

        # ledger 已 exported
        with (runs_dir / f"{run_id}.json").open(encoding="utf-8") as f:
            data = json.load(f)
        assert data["state"] == "exported"
        assert data["exported_at"] is not None
        assert data["reviewer"] == "export-sub"

    def test_export_without_confirm_exits_nonzero(
        self, runs_dir: Path, tmp_path: Path
    ) -> None:
        proc_solve = _run_cli(
            "solve",
            str(INDICATORS),
            str(POLICY),
            "--reviewer",
            "skip-sub",
            "--out-dir",
            str(runs_dir),
            "--quiet",
        )
        run_id = proc_solve.stdout.strip()
        xlsx = tmp_path / "skip.xlsx"
        proc = _run_cli(
            "export",
            run_id,
            "--out",
            str(xlsx),
            "--reviewer",
            "skip-sub",
            "--out-dir",
            str(runs_dir),
        )
        assert proc.returncode != 0
        assert not xlsx.exists()