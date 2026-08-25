"""``fqcheck confirm`` 子命令模块（task 23 拆分）。

职责
====

按 spec §3 + §4 推状态 ``proposed → confirmed``。

主入口 ``run_confirm(runs_dir, run_id, reviewer) -> RunRecord``：

1. ``ledger.state.confirm`` 真源（task 21）：reviewer 必填 + 状态机守卫
   + append-only（不重写 ledger 主内容，仅写 reviewer / state / timestamp）；
2. 返回更新后的 ``RunRecord``（含 ``confirmed_at``）。

typer 命令包装在 ``cli/main.py`` 内（避免双层装饰 typer 的副作用）。

reviewer 解析策略（``resolve_reviewer``）：

- ``--reviewer`` 参数（已 strip）→ 直接用；
- 环境变量 ``FIELD_QC_DEFAULT_REVIEWER``（已 strip）→ 兜底；
- TTY 交互 prompt → 仅当 stdin 是 TTY 时；
- 非 TTY（CI / 测试 / pipe）→ 抛 ``ReviewerRequiredError``（**严格模式**，
  区别于 ``list/show`` 不需要 reviewer）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

import typer

from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    ReviewerRequiredError,
    confirm,
)
from field_qc_check.ledger.store import RunRecord


# 严格模式：非 TTY 缺 reviewer 不静默回退
ENV_VAR_DEFAULT_REVIEWER = "FIELD_QC_DEFAULT_REVIEWER"


# ---------- reviewer 解析 ----------
def resolve_reviewer(reviewer: Optional[str]) -> str:
    """严格解析 reviewer（confirm/export 专用）。

    顺序：

    1. ``--reviewer`` 参数（已 strip）；
    2. 环境变量 ``FIELD_QC_DEFAULT_REVIEWER``；
    3. TTY 交互 prompt；
    4. 非 TTY → 抛 ``ReviewerRequiredError``（不静默回退）。

    Raises
    ------
    ReviewerRequiredError
        缺 reviewer 且非 TTY 时。
    """

    if reviewer is not None and str(reviewer).strip():
        return str(reviewer).strip()

    env_val = os.environ.get(ENV_VAR_DEFAULT_REVIEWER)
    if env_val and env_val.strip():
        return env_val.strip()

    if sys.stdin.isatty():
        prompted = typer.prompt("复核人姓名（reviewer）").strip()
        if prompted:
            return prompted

    # 非 TTY / 无任何兜底：报错（区别于 main.py 的「回退 demo」语义）
    raise ReviewerRequiredError(
        "reviewer 必填（confirm 必须由人签字）；请通过 --reviewer 或 "
        "FIELD_QC_DEFAULT_REVIEWER 显式传入"
    )


# ---------- 主入口 ----------
def run_confirm(
    runs_dir: Path,
    run_id: str,
    reviewer: str,
) -> RunRecord:
    """执行 confirm 主路径（state.confirm 真源）。

    Parameters
    ----------
    runs_dir
        run 落盘目录。
    run_id
        要复核的 run。
    reviewer
        复核人姓名（**已 strip**）。

    Returns
    -------
    RunRecord
        状态推进后的记录（含 confirmed_at）。

    Raises
    ------
    ReviewerRequiredError
        reviewer 空 / 空白。
    InvalidTransition
        非法跳转（已 confirmed 再 confirm / proposed → exported 等）。
    ImmutableRecordError
        已 exported（terminal）再 confirm。
    FileNotFoundError
        run_id 不存在。
    """

    reviewer_clean = str(reviewer).strip() if reviewer is not None else ""
    if not reviewer_clean:
        raise ReviewerRequiredError("reviewer 必填（confirm 必须由人签字）")

    return confirm(Path(runs_dir), run_id, reviewer_clean)


def render_confirm(record: RunRecord) -> str:
    """渲染 confirm 命令的输出（typer 友好）。"""

    return "\n".join(
        [
            f"run_id  : {record.run_id}",
            f"state   : {record.state}",
            f"reviewer: {record.reviewer}",
            f"confirm_at: {record.confirmed_at}",
        ]
    )


__all__ = [
    "resolve_reviewer",
    "run_confirm",
    "render_confirm",
]