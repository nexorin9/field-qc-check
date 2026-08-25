"""``fqcheck export`` 子命令模块（task 23 拆分）。

职责
====

按 spec §3 + §2.4 从 ``confirmed`` run 导出整改清单 Excel，含 14 列残差 +
3 列审计字段（reviewer / confirm_at / exported_at）。

主入口 ``run_export(runs_dir, run_id, *, reviewer, out_path) -> ExportResult``：

1. ``ledger.state.export_run`` 真源（task 21）：state.confirm → exported；
   校验 confirmed_at 已落盘（前置未 confirm → ``InvalidTransition``）；
2. 组装 ``EXPORT_TABLE_COLUMNS`` 行 dict（含审计字段）；
3. ``pd.DataFrame.to_excel(out_path)`` 写盘；
4. 返回 ``ExportResult`` 结构（含 record + xlsx 路径 + 行数）。

typer 命令包装在 ``cli/main.py`` 内。

reviewer 解析复用 ``confirm_cmd.resolve_reviewer``（同款严格模式）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from field_qc_check.cli.confirm_cmd import resolve_reviewer
from field_qc_check.cli.show_cmd import RESIDUAL_TABLE_COLUMNS
from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    ReviewerRequiredError,
    export_run,
)
from field_qc_check.ledger.store import RunRecord


# 残差表 / 摘要列顺序（与 cli/main.py 一致；供 dashboard / Excel 复用）
EXPORT_TABLE_COLUMNS: list[str] = list(RESIDUAL_TABLE_COLUMNS) + [
    "reviewer",
    "confirm_at",
    "exported_at",
]


# ---------- 视图数据结构 ----------
@dataclass
class ExportResult:
    """export 命令的执行结果（供 main / 测试复用）。"""

    record: RunRecord
    xlsx_path: Path
    n_rows: int
    n_high: int
    n_med: int
    n_low: int

    def to_dict(self) -> dict:
        return {
            "run_id": self.record.run_id,
            "state": self.record.state,
            "xlsx_path": str(self.xlsx_path),
            "n_rows": self.n_rows,
            "n_high": self.n_high,
            "n_med": self.n_med,
            "n_low": self.n_low,
        }


# ---------- helper ----------
def _row_to_dict(row: dict) -> dict:
    """残差 dict → 行 dict（统一列顺序）。"""

    return {k: row.get(k) for k in EXPORT_TABLE_COLUMNS}


def _audit_fields(record: RunRecord) -> dict:
    """组装审计字段（reviewer + confirm_at + exported_at）。"""

    return {
        "reviewer": record.reviewer or "",
        "confirm_at": record.confirmed_at or "",
        "exported_at": record.exported_at or "",
    }


# ---------- 主入口 ----------
def run_export(
    runs_dir: Path,
    run_id: str,
    *,
    reviewer: str,
    out_path: Path,
) -> ExportResult:
    """执行 export 主路径（state.export_run 真源 → 写 Excel）。

    Parameters
    ----------
    runs_dir
        run 落盘目录。
    run_id
        已 confirmed 的 run。
    reviewer
        复核人姓名（**已 strip**）；用于签名 ``exported_at`` 审计字段。
    out_path
        导出 Excel 路径（.xlsx）。

    Returns
    -------
    ExportResult
        含 ``record`` + ``xlsx_path`` + 行数 + 优先级摘要。

    Raises
    ------
    ReviewerRequiredError
        reviewer 空 / 空白。
    InvalidTransition
        前置未 confirm（confirmed_at 为空）。
    ImmutableRecordError
        已 exported（terminal）再 export。
    FileNotFoundError
        run_id 不存在。
    """

    reviewer_clean = str(reviewer).strip() if reviewer is not None else ""
    if not reviewer_clean:
        raise ReviewerRequiredError("reviewer 必填（export 必须由人签字）")

    runs_dir = Path(runs_dir)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. 推 confirmed → exported
    record: RunRecord = export_run(runs_dir, run_id, reviewer_clean)

    # 2. 组装行（含审计字段）
    audit = _audit_fields(record)
    rows_dicts = [_row_to_dict({**dict(r), **audit}) for r in (record.residuals or [])]

    # 3. 写 Excel
    df = pd.DataFrame(rows_dicts, columns=EXPORT_TABLE_COLUMNS)
    df.to_excel(out_path, index=False)

    # 4. 摘要
    summary = record.priority_summary or {}

    return ExportResult(
        record=record,
        xlsx_path=out_path,
        n_rows=len(df),
        n_high=int(summary.get("high", 0)),
        n_med=int(summary.get("med", 0)),
        n_low=int(summary.get("low", 0)),
    )


def render_export(result: ExportResult) -> str:
    """渲染 export 命令的输出（typer 友好）。"""

    record = result.record
    return "\n".join(
        [
            f"run_id  : {record.run_id}",
            f"state   : {record.state}",
            f"reviewer: {record.reviewer}",
            f"policy  : {record.policy_version}",
            f"confirm_at: {record.confirmed_at}",
            f"exported  : {record.exported_at}",
            f"xlsx    : {result.xlsx_path}",
            f"rows    : {result.n_rows}",
            f"summary : high={result.n_high}, med={result.n_med}, low={result.n_low}",
        ]
    )


__all__ = [
    "EXPORT_TABLE_COLUMNS",
    "ExportResult",
    "run_export",
    "render_export",
]