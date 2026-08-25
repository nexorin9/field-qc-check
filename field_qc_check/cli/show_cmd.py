"""``fqcheck show`` 子命令模块（task 23 拆分）。

职责
====

按 spec §3 打印单条 run 的残差表 + 优先级摘要。

主入口 ``run_show(runs_dir, run_id, *, top) -> ShowView``：

1. ``get_run(runs_dir, run_id)`` 拿 ``RunRecord``；
2. ``summarize_residuals`` 重算 summary（保持与 task 19 一致；
   不依赖 ledger 中存的 priority_summary，便于手工编辑 ledger 后仍可重算）；
3. ``top_n_by_priority`` 取 |z_score| desc 前 N 条（None = 全部）；
4. 返回 ``ShowView`` 结构（含 metadata + residuals + summary）。

typer 命令包装在 ``cli/main.py`` 内；``render_show`` 把视图渲染成
可直接打印的字符串。

reviewer 不参与（show 只读）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

from field_qc_check.ledger.store import RunRecord, get_run
from field_qc_check.solver.summary import (
    DEFAULT_TOP_N,
    SummaryView,
    summarize_residuals,
    top_n_by_priority,
)
from field_qc_check.solver.residual import ResidualRow


# 残差表 / 摘要列顺序（与 cli/main.py 一致；供 dashboard / Excel 复用）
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


# ---------- 视图数据结构 ----------
@dataclass
class ShowView:
    """show 命令视图：run metadata + 残差行 + 摘要。"""

    run_id: str
    state: str
    policy_version: str
    source: str
    reviewer: Optional[str]
    created_at: str
    confirmed_at: Optional[str]
    exported_at: Optional[str]
    problem_hash: str
    summary: SummaryView
    residuals: list[ResidualRow]
    top_applied: Optional[int] = None
    truncated: bool = False

    def header_dict(self) -> dict:
        """把 metadata 字段打包成 dict（供 dashboard / 测试断言）。"""

        return {
            "run_id": self.run_id,
            "state": self.state,
            "policy_version": self.policy_version,
            "source": self.source,
            "reviewer": self.reviewer,
            "created_at": self.created_at,
            "confirmed_at": self.confirmed_at,
            "exported_at": self.exported_at,
            "problem_hash": self.problem_hash,
            "summary": self.summary.to_dict(),
            "top_applied": self.top_applied,
            "truncated": self.truncated,
            "n_residuals": len(self.residuals),
        }


# ---------- helper ----------
def _row_to_dict(row: ResidualRow) -> dict:
    """ResidualRow → 行 dict（统一列顺序）。"""

    if hasattr(row, "to_dict"):
        d = row.to_dict()
    else:
        d = dict(row)
    return {k: d.get(k) for k in RESIDUAL_TABLE_COLUMNS}


def _residuals_dicts_to_rows(residuals_dicts: list[dict]) -> list[ResidualRow]:
    """把 ledger 落盘的 dict 列表还原成 ResidualRow。"""

    out: list[ResidualRow] = []
    for d in residuals_dicts:
        # ResidualRow 接受 keyword args；缺的字段给 None 兜底
        kwargs = {k: d.get(k) for k in (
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
        )}
        out.append(ResidualRow(**kwargs))
    return out


# ---------- 主入口 ----------
def run_show(
    runs_dir: Path,
    run_id: str,
    *,
    top: Optional[int] = None,
) -> ShowView:
    """执行 show 主路径。

    Parameters
    ----------
    runs_dir
        run 落盘目录。
    run_id
        要查看的 run。
    top
        仅显示前 N 条（按 |z_score| desc）；``None`` 表示全部。

    Returns
    -------
    ShowView
        含 metadata + 残差行 + summary。

    Raises
    ------
    FileNotFoundError
        run_id 不存在。
    """

    runs_dir = Path(runs_dir)
    record: RunRecord = get_run(runs_dir, run_id)

    # ledger 里的 residuals 是 dict 列表，还原成 ResidualRow 喂给 summary 模块
    all_rows = _residuals_dicts_to_rows(record.residuals or [])

    # summary：summarize_residuals 优先用 row.priority（ledger 落盘时已
    # 由 rank_many 打齐），空时自动补齐。
    summary = summarize_residuals(all_rows, run_id=run_id)

    # residuals 视图：top 截断
    truncated = False
    rows_view = all_rows
    if top is not None and top > 0:
        rows_view = top_n_by_priority(all_rows, n=int(top))
        truncated = (len(rows_view) < len(all_rows))

    return ShowView(
        run_id=record.run_id,
        state=record.state,
        policy_version=record.policy_version,
        source=record.source,
        reviewer=record.reviewer,
        created_at=record.created_at,
        confirmed_at=record.confirmed_at,
        exported_at=record.exported_at,
        problem_hash=record.problem_hash,
        summary=summary,
        residuals=rows_view,
        top_applied=int(top) if top is not None and top > 0 else None,
        truncated=truncated,
    )


# ---------- 渲染 ----------
def render_header(view: ShowView) -> str:
    """渲染 show 命令的头部 metadata 段（不含残差表）。"""

    lines = [
        f"run_id  : {view.run_id}",
        f"state   : {view.state}",
        f"policy  : {view.policy_version}  ({view.source})",
        f"reviewer: {view.reviewer or '-'}",
        f"created : {view.created_at}",
    ]
    if view.confirmed_at:
        lines.append(f"confirm : {view.confirmed_at}")
    if view.exported_at:
        lines.append(f"export  : {view.exported_at}")
    short_hash = (view.problem_hash[:16] + "…") if view.problem_hash else "-"
    lines.append(f"hash    : {short_hash}")
    counts = view.summary.counts
    hml = ", ".join(f"{k}={counts.get(k, 0)}" for k in ("high", "med", "low"))
    lines.append(f"summary : {hml}")
    return "\n".join(lines)


def render_residuals_table(view: ShowView) -> str:
    """渲染残差表段（pandas to_string）。"""

    if not view.residuals:
        return "(无残差行)"

    rows_dicts = [_row_to_dict(r) for r in view.residuals]
    df = pd.DataFrame(rows_dicts, columns=RESIDUAL_TABLE_COLUMNS)
    return df.to_string(index=False)


def render_show(view: ShowView) -> str:
    """完整 show 输出（header + 残差表）。"""

    parts = [render_header(view), render_residuals_table(view)]
    if view.truncated:
        parts.append(f"(已截断：仅显示前 {view.top_applied} 条)")
    return "\n".join(parts)


__all__ = [
    "RESIDUAL_TABLE_COLUMNS",
    "DEFAULT_TOP_N",
    "ShowView",
    "run_show",
    "render_header",
    "render_residuals_table",
    "render_show",
]