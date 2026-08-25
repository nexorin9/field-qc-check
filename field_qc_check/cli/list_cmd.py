"""``fqcheck list`` 子命令模块（task 23 拆分）。

职责
====

按 spec §3 列台账：默认表格视图（run_id / 状态 / 政策版本 / 复核人 /
高/中/低异常行数 / 创建时间），``--json`` 输出 JSON Lines。

纯业务逻辑函数 ``run_list(runs_dir, *, limit, json_output) -> ListView``，
typer 命令包装在 ``cli/main.py`` 内（避免双层装饰 typer 的副作用，
与 ``solve_cmd`` 模式一致）。

reviewer 不参与（list 只读）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from field_qc_check.ledger.store import RunRecord, list_runs


# 残差表 / 摘要列顺序（与 cli/main.py 一致；供 dashboard / Excel 复用）
ENV_VAR_LEDGER_DIR = "FIELD_QC_LEDGER_DIR"
DEFAULT_RUNS_DIR = "./runs"


# ---------- 视图数据结构 ----------
@dataclass
class ListRow:
    """列表视图单行：run_id + 状态 + 政策 + 复核人 + 摘要 + 时间。"""

    run_id: str
    state: str
    policy_version: str
    source: str
    reviewer: Optional[str]
    high: int
    med: int
    low: int
    created_at: str
    confirmed_at: Optional[str]
    exported_at: Optional[str]

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "state": self.state,
            "policy_version": self.policy_version,
            "source": self.source,
            "reviewer": self.reviewer,
            "high": self.high,
            "med": self.med,
            "low": self.low,
            "created_at": self.created_at,
            "confirmed_at": self.confirmed_at,
            "exported_at": self.exported_at,
        }


@dataclass
class ListView:
    """list 命令的视图：行列表 + 目录是否为空。"""

    runs_dir: Path
    rows: list[ListRow]
    empty: bool

    def to_dict(self) -> dict:
        return {
            "runs_dir": str(self.runs_dir),
            "empty": self.empty,
            "rows": [r.to_dict() for r in self.rows],
        }


# ---------- helper ----------
def _resolve_runs_dir(out_dir: Optional[Path]) -> Path:
    """解析 runs 目录：CLI --out-dir > 环境变量 > 默认 ./runs。"""

    if out_dir is not None:
        return Path(out_dir)
    env_val = os.environ.get(ENV_VAR_LEDGER_DIR)
    if env_val:
        return Path(env_val)
    return Path(DEFAULT_RUNS_DIR)


def _record_to_row(record: RunRecord) -> ListRow:
    """RunRecord → ListRow（拆 priority_summary 三档）。"""

    summary = record.priority_summary or {}
    return ListRow(
        run_id=record.run_id,
        state=record.state,
        policy_version=record.policy_version,
        source=record.source,
        reviewer=record.reviewer,
        high=int(summary.get("high", 0)),
        med=int(summary.get("med", 0)),
        low=int(summary.get("low", 0)),
        created_at=record.created_at,
        confirmed_at=record.confirmed_at,
        exported_at=record.exported_at,
    )


# ---------- 主入口 ----------
def run_list(
    runs_dir: Path,
    *,
    limit: int = 20,
) -> ListView:
    """列出 runs_dir 下的所有 run（按 mtime desc）。

    Parameters
    ----------
    runs_dir
        run 落盘目录。
    limit
        最大返回行数（None / 0 表示全部）。

    Returns
    -------
    ListView
        ``empty=True`` 表示台账不存在 / 无记录；``rows`` 列表按 mtime desc。
    """

    runs_dir = Path(runs_dir)
    if not runs_dir.exists():
        return ListView(runs_dir=runs_dir, rows=[], empty=True)

    records = list_runs(runs_dir, limit=limit if limit and limit > 0 else None)
    rows = [_record_to_row(r) for r in records]
    return ListView(runs_dir=runs_dir, rows=rows, empty=(len(rows) == 0))


def render_table(view: ListView) -> str:
    """把 ListView 渲染成表格字符串（typer 友好）。"""

    if view.empty:
        return "(空台账)"

    headers = ("run_id", "state", "policy", "reviewer", "high/med/low", "created_at")
    out_lines = [
        f"{headers[0]:<34} {headers[1]:<10} {headers[2]:<8} "
        f"{headers[3]:<14} {headers[4]:<14} {headers[5]}",
        "-" * 110,
    ]
    for r in view.rows:
        hml = f"{r.high}/{r.med}/{r.low}"
        out_lines.append(
            f"{r.run_id:<34} {r.state:<10} {r.policy_version:<8} "
            f"{(r.reviewer or '-'):<14} {hml:<14} {r.created_at}"
        )
    return "\n".join(out_lines)


def render_json_lines(view: ListView) -> str:
    """把 ListView 渲染成 JSON Lines（每行一条 run）。"""

    lines = []
    for r in view.rows:
        lines.append(
            json.dumps(
                {
                    "run_id": r.run_id,
                    "state": r.state,
                    "policy_version": r.policy_version,
                    "reviewer": r.reviewer,
                    "created_at": r.created_at,
                    "confirmed_at": r.confirmed_at,
                    "exported_at": r.exported_at,
                    "priority_summary": {
                        "high": r.high,
                        "med": r.med,
                        "low": r.low,
                    },
                },
                ensure_ascii=False,
            )
        )
    return "\n".join(lines)


__all__ = [
    "ListRow",
    "ListView",
    "run_list",
    "render_table",
    "render_json_lines",
]