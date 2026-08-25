"""``fqcheck solve`` 子命令模块（task 22 拆分）。

职责
====

按 spec §3 拼装「Excel + 制度红线 → 残差表 → 台账」一条主路径：

1. ``load_indicators`` 读 Excel → ``ExcelRow[]``
2. ``load_policy`` 读 JSON → ``RedlineJSON``
3. ``build_problem`` 把 ``ExcelRow[] + RedlineJSON`` 拼成 ``ProblemSpec``
4. ``rolling_baseline`` 按 (dept, disease, month, indicator) 算历史同期 baseline
5. ``compute_weights`` 按 ExcelRow 缺字段状态算权重（0.1 / 1.0）
6. ``build_factory_dispatch`` 按 policy_version 选制品生成运行时 ``Problem``
7. ``solve(problem, weights=...)`` → ``SolverResult``
8. ``build_residual_table`` + ``rank_many`` → ``ResidualRow[]``
9. ``save_run`` 落盘到 ``runs/<run_id>.json``
10. 残差表 CSV 写到 ``runs/<run_id>.residuals.csv``
11. ``summarize_residuals`` 输出 high / med / low 摘要

reviewer 严格策略
----------------

``--reviewer`` 缺省时：

- stdin 是 TTY → 强制交互式 prompt
- stdin 非 TTY（CI / 测试 / pipe）→ ``typer.Exit(code=2)``

（区别于 ``main.py`` 内旧 ``_resolve_reviewer`` 的「非 TTY 回退 demo」语义。
本模块在 CI 环境强制显式 --reviewer，便于审计链完整。）

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/scripts/make_docs.py`` 的"输入 → 主函数 → 输出"主路径；
- ``源仓库/generate_template_specializations.py`` 的 factory dispatch。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd
import typer

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import (
    build_problem,
    load_indicators,
    load_policy,
)
from field_qc_check.ledger.store import save_run
from field_qc_check.solver.baseline import rolling_baseline
from field_qc_check.solver.fit import solve as solve_lsq
from field_qc_check.solver.priority import rank_many
from field_qc_check.solver.residual import ResidualRow, build_residual_table
from field_qc_check.solver.summary import summarize_residuals
from field_qc_check.solver.weight import compute_weights


# 残差表 CSV 列顺序（与 cli/main.py 一致；供 dashboard / Excel 复用）
RESIDUAL_TABLE_COLUMNS: list[str] = [
    "department_code",
    "department_name",
    "disease_icd10",
    "month",
    "indicator",
    "observed",
    "baseline",
    "residual",
    "z_score",
    "priority",
    "bound_violated",
    "unobserved",
    "policy_version",
    "source",
]


@dataclass
class SolveResult:
    """solve 子命令的执行结果（供 main / 测试复用）。"""

    run_id: str
    reviewer: str
    policy_version: str
    source: str
    ledger_path: Path
    residuals_csv: Path
    priority_summary: dict
    solver_meta: dict
    residuals: list  # ResidualRow 列表


def _resolve_runs_dir_local(out_dir: Optional[Path]) -> Path:
    """解析 runs 目录：CLI --out-dir > 环境变量 > 默认 ./runs。"""

    if out_dir is not None:
        return Path(out_dir)
    env_val = os.environ.get("FIELD_QC_LEDGER_DIR")
    if env_val:
        return Path(env_val)
    return Path("./runs")


def _resolve_reviewer_strict(reviewer: Optional[str]) -> str:
    """reviewer 严格解析：缺省 + 非 TTY → 报错（exit code 2）。

    顺序：``--reviewer`` 参数 → 环境变量 ``FIELD_QC_DEFAULT_REVIEWER`` →
    TTY 交互 prompt → 非 TTY 报错退出。
    """

    if reviewer is not None and reviewer.strip():
        return reviewer.strip()

    env_val = os.environ.get("FIELD_QC_DEFAULT_REVIEWER")
    if env_val and env_val.strip():
        return env_val.strip()

    if sys.stdin.isatty():
        return typer.prompt("复核人姓名（reviewer）").strip()

    # 非 TTY（CI / 测试 / pipe）：不静默回退，避免审计链出现不明 reviewer
    typer.echo(
        "[error] reviewer 缺省且 stdin 非 TTY；"
        "请通过 --reviewer 或环境变量 FIELD_QC_DEFAULT_REVIEWER 显式传入",
        err=True,
    )
    raise typer.Exit(code=2)


def _row_to_dict(row: ResidualRow) -> dict:
    """ResidualRow → 行 dict（统一列顺序）。"""

    if hasattr(row, "to_dict"):
        d = row.to_dict()
    else:
        d = dict(row)
    return {k: d.get(k) for k in RESIDUAL_TABLE_COLUMNS}


def _rows_to_dataframe(rows: list[ResidualRow]) -> pd.DataFrame:
    return pd.DataFrame([_row_to_dict(r) for r in rows], columns=RESIDUAL_TABLE_COLUMNS)


def _format_priority_summary(summary: dict) -> str:
    if not summary:
        return "(无)"
    counts = summary.get("counts") if isinstance(summary, dict) else None
    if isinstance(counts, dict):
        return ", ".join(f"{k}={v}" for k, v in counts.items())
    return ", ".join(f"{k}={v}" for k, v in summary.items())


def run_solve(
    indicators_path: Path,
    policy_path: Path,
    *,
    runs_dir: Path,
    reviewer: Optional[str] = None,
    baseline_window: int = 6,
    quiet: bool = False,
) -> SolveResult:
    """执行 solve 主路径（不直接走 typer，便于测试 + 其他入口复用）。

    Returns
    -------
    SolveResult
        含 run_id / ledger_path / residuals_csv / 摘要 / 求解器元数据。
    """

    runs_dir.mkdir(parents=True, exist_ok=True)
    reviewer_clean = _resolve_reviewer_strict(reviewer)

    # 1. 加载
    valid, bad = load_indicators(indicators_path)
    if bad:
        typer.echo(f"[warn] Excel 有 {len(bad)} 行校验失败（已跳过）", err=True)
    if not valid:
        typer.echo("错误：Excel 无合法行", err=True)
        raise typer.Exit(code=1)

    redline = load_policy(policy_path)
    spec = build_problem(valid, redline, baseline_window=baseline_window)

    # 2. baseline（按 indicator × (dept, disease, month) 算历史同期均值）
    policy_indicators = list(redline.indicators())
    bl_map = rolling_baseline(
        valid,
        indicators=policy_indicators,
        window=baseline_window,
        policy_version=redline.policy_version,
    )

    # 3. weight（缺字段 → 0.1，正常 → 1.0）
    weights = compute_weights(valid, policy=redline)

    # 4. factory dispatch + solve
    problem = build_factory_dispatch(spec)
    solver_result = solve_lsq(problem, weights=weights)

    # 5. residual + priority
    rows = build_residual_table(solver_result, problem)
    rank_many(rows)
    summary = summarize_residuals(rows).to_dict()

    # 6. ledger 落盘（priority_summary 内部自动算）
    run_id, ledger_path, _record = save_run(
        runs_dir,
        None,
        problem,
        solver_result,
        rows,
        policy_version=redline.policy_version,
        source=redline.source,
        reviewer=reviewer_clean,
        meta={"baseline_fallback_keys": len(bl_map.fallback_keys)},
    )

    # 7. 残差表 CSV
    csv_path = ledger_path.with_suffix(".residuals.csv")
    df = _rows_to_dataframe(rows)
    df.to_csv(csv_path, index=False)

    solver_meta = {
        "nfev": solver_result.nfev,
        "status": solver_result.status,
        "cost": float(solver_result.cost) if solver_result.cost is not None else None,
        "n_residuals": len(rows),
        "n_infeasible_bounds": len(solver_result.infeasible_bounds or []),
        "baseline_fallback_keys": len(bl_map.fallback_keys),
    }

    if not quiet:
        typer.echo(f"run_id   : {run_id}")
        typer.echo(f"reviewer : {reviewer_clean}")
        typer.echo(f"policy   : {redline.policy_version}  ({redline.source})")
        typer.echo(f"ledger   : {ledger_path}")
        typer.echo(f"residuals: {csv_path}")
        typer.echo(f"summary  : {_format_priority_summary(summary)}")
        typer.echo(
            f"fitted   : nfev={solver_result.nfev}, "
            f"status={solver_result.status}, "
            f"baseline_fallback={len(bl_map.fallback_keys)}"
        )

    return SolveResult(
        run_id=run_id,
        reviewer=reviewer_clean,
        policy_version=redline.policy_version,
        source=redline.source,
        ledger_path=ledger_path,
        residuals_csv=csv_path,
        priority_summary=summary,
        solver_meta=solver_meta,
        residuals=rows,
    )


# ---------- typer command ----------
# 注：typer 命令包装在 cli/main.py 内；本模块只导出「纯业务逻辑」
# ``run_solve(...)`` 与 ``SolveResult`` 供 main / 测试 / 其他入口复用。
# 这避免在 solve_cmd 模块与 main 模块之间双层装饰 typer 时 OptionInfo
# 默认值的副作用（typer 0.25.1 在重新装饰时会对默认 OptionInfo 触发调用）。
solve_command = None  # type: ignore[assignment]  # 标记：typer 命令定义在 cli/main.py


__all__ = [
    "SolveResult",
    "run_solve",
    "RESIDUAL_TABLE_COLUMNS",
]
