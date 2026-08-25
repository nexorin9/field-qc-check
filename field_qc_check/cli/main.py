"""CLI 入口 — ``fqcheck`` 五个子命令（solve / list / show / confirm / export）。

设计要点
========

- ``solve``：拆到 ``cli/solve_cmd.py``（task 22 拆分），整合 baseline + weight
  + factory dispatch → 残差表 → ledger 落盘 + CSV；reviewer 严格模式。
- ``list``：拆到 ``cli/list_cmd.py``（task 23 拆分），仅台账只读。
- ``show``：拆到 ``cli/show_cmd.py``（task 23 拆分），summary 由
  ``solver.summary`` 模块复用，不依赖 ledger 内字段。
- ``confirm``：拆到 ``cli/confirm_cmd.py``（task 23 拆分），调
  ``ledger.state.confirm`` 真源（task 21）。
- ``export``：拆到 ``cli/export_cmd.py``（task 23 拆分），调
  ``ledger.state.export_run`` 真源 + 写 Excel（含 reviewer /
  confirm_at / policy_version 等审计字段）。

reviewer 缺省策略
-----------------

- list / show 子命令不需要 reviewer；
- ``solve``（solve_cmd）严格：缺省 + 非 TTY → 报错退出（code 2）；
- confirm / export 严格：缺省 + 非 TTY → 报错退出（code 2）。

参考来源（仅作模式证据，禁写 README）：
- ``scripts/make_docs.py`` 的"输入 → 主函数 → 输出"主路径；
- ``源仓库/partitioned_matrix_view_template.py`` 的工厂条件
  分发（policy_version 选制品）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

import typer

from field_qc_check.cli.confirm_cmd import (
    resolve_reviewer as _resolve_reviewer_strict,
)
from field_qc_check.cli.confirm_cmd import run_confirm, render_confirm
from field_qc_check.cli.export_cmd import run_export, render_export
from field_qc_check.cli.list_cmd import (
    ListView,
    render_json_lines,
    render_table,
    run_list,
)
from field_qc_check.cli.show_cmd import run_show, render_show
from field_qc_check.cli.solve_cmd import (
    RESIDUAL_TABLE_COLUMNS as _SOLVE_RESIDUAL_TABLE_COLUMNS,
)
from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    ReviewerRequiredError,
)


# ---------- CLI app ----------
app = typer.Typer(
    name="fqcheck",
    help="质控现场指标核对系统 CLI：求解 / 台账 / 确认 / 导出",
    no_args_is_help=True,
    add_completion=False,
)

# 环境变量配置
ENVVAR_LEDGER_DIR = "FIELD_QC_LEDGER_DIR"
ENVVAR_DEFAULT_REVIEWER = "FIELD_QC_DEFAULT_REVIEWER"

# 残差表 / 摘要列顺序（供 CLI / Excel / Web 看板复用；与 solve_cmd 一致）
RESIDUAL_TABLE_COLUMNS: list[str] = list(_SOLVE_RESIDUAL_TABLE_COLUMNS)
EXPORT_TABLE_COLUMNS: list[str] = RESIDUAL_TABLE_COLUMNS + [
    "reviewer",
    "confirm_at",
    "exported_at",
]


# ---------- helper ----------
def _resolve_runs_dir(out_dir: Optional[Path]) -> Path:
    """解析 runs 目录：CLI --out-dir > 环境变量 > 默认 ./runs。"""

    if out_dir is not None:
        return Path(out_dir)
    env_val = os.environ.get(ENVVAR_LEDGER_DIR)
    if env_val:
        return Path(env_val)
    return Path("./runs")


def _resolve_reviewer(reviewer: Optional[str]) -> str:
    """confirm/export 子命令的 reviewer 解析（严格模式）。

    见 ``cli.confirm_cmd.resolve_reviewer``。
    """

    return _resolve_reviewer_strict(reviewer)


# ---------- solve ----------
# 委托给 cli/solve_cmd.py（task 22 拆分；整合 baseline + weight + factory dispatch）。
# 注：solve_command 是裸函数（不带 typer 装饰），main.py 在此装饰一次。
def _solve_wrapper(
    ctx: typer.Context,
    indicators: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=False,
        help="脱敏指标 Excel（.xlsx）",
    ),
    policy: Path = typer.Argument(
        ...,
        exists=True,
        file_okay=True,
        dir_okay=False,
        help="制度红线 JSON",
    ),
    out_dir: Optional[Path] = typer.Option(
        None,
        "--out-dir",
        help="run 落盘目录（默认 ./runs 或 $FIELD_QC_LEDGER_DIR）",
    ),
    reviewer: Optional[str] = typer.Option(
        None,
        "--reviewer",
        help="复核人姓名（缺省：TTY 交互 / 非 TTY 报错）",
    ),
    baseline_window: int = typer.Option(
        6,
        "--baseline-window",
        min=1,
        max=24,
        help="历史同期均值窗口月数",
    ),
    quiet: bool = typer.Option(
        False,
        "--quiet",
        "-q",
        help="仅输出 run_id（供脚本管道）",
    ),
) -> None:
    """求解 + 落盘 + 残差 CSV（拆分自 task 9 的 solve 子命令）。"""

    from field_qc_check.cli.solve_cmd import run_solve

    runs_dir: Path
    if out_dir is not None:
        runs_dir = Path(out_dir)
    else:
        env_val = os.environ.get(ENVVAR_LEDGER_DIR)
        runs_dir = Path(env_val) if env_val else Path("./runs")

    result = run_solve(
        indicators,
        policy,
        runs_dir=runs_dir,
        reviewer=reviewer,
        baseline_window=baseline_window,
        quiet=quiet,
    )

    if quiet:
        typer.echo(result.run_id)


app.command(name="solve")(_solve_wrapper)


# ---------- list ----------
@app.command(name="list")
def list_cmd(
    out_dir: Optional[Path] = typer.Option(
        None,
        "--out-dir",
        help="run 落盘目录（默认 ./runs 或 $FIELD_QC_LEDGER_DIR）",
    ),
    limit: int = typer.Option(20, "--limit", "-n", min=1),
    json_output: bool = typer.Option(False, "--json", help="输出 JSON 行"),
) -> None:
    """列台账（run_id / 时间 / policy_version / 状态）。"""

    runs_dir = _resolve_runs_dir(out_dir)
    view: ListView = run_list(runs_dir, limit=limit)

    if json_output:
        rendered = render_json_lines(view)
        if rendered:
            typer.echo(rendered)
        return

    typer.echo(render_table(view))


# ---------- show ----------
@app.command()
def show(
    run_id: str = typer.Argument(..., help="run_id（ledger/run_id.json 的 stem）"),
    out_dir: Optional[Path] = typer.Option(
        None,
        "--out-dir",
        help="run 落盘目录（默认 ./runs 或 $FIELD_QC_LEDGER_DIR）",
    ),
    top: Optional[int] = typer.Option(
        None,
        "--top",
        "-n",
        help="仅显示 |z_score| 最大的前 N 条（其余省略）",
    ),
) -> None:
    """打印残差表 + 摘要。"""

    runs_dir = _resolve_runs_dir(out_dir)
    view = run_show(runs_dir, run_id, top=top)
    typer.echo(render_show(view))


# ---------- confirm ----------
@app.command(name="confirm")
def confirm_cmd(
    run_id: str = typer.Argument(..., help="run_id"),
    reviewer: Optional[str] = typer.Option(
        None,
        "--reviewer",
        help="复核人姓名（必填；缺省按 TTY 策略）",
    ),
    out_dir: Optional[Path] = typer.Option(
        None,
        "--out-dir",
        help="run 落盘目录（默认 ./runs 或 $FIELD_QC_LEDGER_DIR）",
    ),
) -> None:
    """推状态 proposed → confirmed。reviewer 必填。"""

    runs_dir = _resolve_runs_dir(out_dir)
    try:
        reviewer_clean = _resolve_reviewer(reviewer)
    except ReviewerRequiredError as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=2)

    try:
        record = run_confirm(runs_dir, run_id, reviewer_clean)
    except ReviewerRequiredError as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=2)
    except (InvalidTransition, ImmutableRecordError, FileNotFoundError) as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=3)

    typer.echo(render_confirm(record))


# ---------- export ----------
@app.command()
def export(
    run_id: str = typer.Argument(..., help="run_id（必须先 confirm）"),
    out: Path = typer.Option(
        ...,
        "--out",
        "-o",
        help="导出 Excel 路径（.xlsx）",
    ),
    reviewer: Optional[str] = typer.Option(
        None,
        "--reviewer",
        help="复核人姓名（必填；缺省按 TTY 策略）",
    ),
    out_dir: Optional[Path] = typer.Option(
        None,
        "--out-dir",
        help="run 落盘目录（默认 ./runs 或 $FIELD_QC_LEDGER_DIR）",
    ),
) -> None:
    """从 confirmed run 导出整改清单 Excel（含 reviewer / confirm_at / policy_version）。"""

    runs_dir = _resolve_runs_dir(out_dir)
    try:
        reviewer_clean = _resolve_reviewer(reviewer)
    except ReviewerRequiredError as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=2)

    try:
        result = run_export(
            runs_dir,
            run_id,
            reviewer=reviewer_clean,
            out_path=out,
        )
    except ReviewerRequiredError as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=2)
    except (InvalidTransition, ImmutableRecordError, FileNotFoundError) as e:
        typer.echo(f"错误：{e}", err=True)
        raise typer.Exit(code=3)

    typer.echo(render_export(result))


# ---------- main ----------
def main() -> None:
    """console_scripts 入口（pyproject [project.scripts] 指向 :app）。"""

    app()


if __name__ == "__main__":
    main()