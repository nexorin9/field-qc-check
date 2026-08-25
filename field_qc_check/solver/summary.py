"""残差表摘要器：按优先级分组统计 + top N 选取（task 19 / spec §3.4）。

设计
====

**职责边界**：本模块只做**摘要 + 排序**，不重算优先级、不改 ``ResidualRow`` 字段。
若传入行 ``row.priority`` 为空，会自动调用 :func:`priority.rank` 补齐
（与 :func:`priority.rank_many` 行为对齐）。

**两个公开函数**：

1. :func:`summarize_residuals` → ``{high: int, med: int, low: int}``，
   直接喂给 CLI ``show`` 子命令的「高/中/低异常行数」段、可粘贴进医务月报。
2. :func:`top_n_by_priority` → ``list[ResidualRow]``，先按 ``priority``
   优先级档排序（同档内按 ``|z_score|`` 降序），再取前 ``n`` 条，供
   Web 看板 / 整改清单 Excel 复用。

**空输入语义**：输入 ``[]`` 时返回 ``{high:0, med:0, low:0}`` 或
``[]``，不抛错（便于 ledger 没跑通 / 数据缺位时的看板降级）。

参考来源（仅作模式证据，禁写 README）：
``源仓库/generate_bundle_adjustment_tests.py`` 的 ORDERINGS × THREAD_CONFIGS
笛卡尔测试矩阵 → 本模块的优先级分组统计 + top N 排序行为同源。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from field_qc_check.solver.priority import (
    HIGH,
    LOW,
    MED,
    rank,
)
from field_qc_check.solver.residual import ResidualRow


# 优先级枚举顺序（用于 summarize_residuals 输出 key 顺序）
PRIORITY_KEYS: tuple[str, ...] = (HIGH, MED, LOW)

# 默认 top_n
DEFAULT_TOP_N = 10


@dataclass(frozen=True)
class SummaryView:
    """摘要视图：分组计数 + 总数 + 来源 run_id（若已写入）。"""

    counts: dict[str, int]
    total: int
    run_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "counts": dict(self.counts),
            "total": self.total,
            "run_id": self.run_id,
        }


def _ensure_priority(row: ResidualRow) -> ResidualRow:
    """若 ``row.priority`` 为空，自动调用 :func:`rank` 补齐。"""

    if row.priority is None or row.priority not in PRIORITY_KEYS:
        row.priority = rank(row)
    return row


def summarize_residuals(
    residuals: Iterable[ResidualRow],
    *,
    run_id: Optional[str] = None,
) -> SummaryView:
    """按优先级统计行数，返回 :class:`SummaryView`。

    Parameters
    ----------
    residuals
        任意可迭代 ``ResidualRow``（list / tuple / generator）。
    run_id
        可选，写入视图便于审计。

    Returns
    -------
    SummaryView
        ``counts`` 永远含 ``high / med / low`` 三个 key（缺位补 0）。
    """

    counts: dict[str, int] = {k: 0 for k in PRIORITY_KEYS}
    total = 0
    for r in residuals:
        _ensure_priority(r)
        level = r.priority
        if level not in counts:
            # 未知标签 → 计入 low（降级显示）
            level = LOW
        counts[level] += 1
        total += 1

    return SummaryView(counts=counts, total=total, run_id=run_id)


def summarize_counts(
    residuals: Iterable[ResidualRow],
    *,
    run_id: Optional[str] = None,
) -> dict[str, int]:
    """便捷函数：仅返回 ``{high, med, low}`` 计数 dict（不带总数 / run_id）。"""

    view = summarize_residuals(residuals, run_id=run_id)
    return dict(view.counts)


def _safe_abs_z(row: ResidualRow) -> float:
    """``|z_score|``；z_score 为 None / NaN / inf → 0.0。"""

    z = row.z_score
    if z is None:
        return 0.0
    try:
        if z != z or z in (float("inf"), float("-inf")):
            return 0.0
        return abs(float(z))
    except (TypeError, ValueError):
        return 0.0


def _sort_key(row: ResidualRow) -> tuple:
    """排序键：(优先级档倒序, |z_score| 倒序, 残差绝对值倒序, 稳定索引)。

    同档内按 ``|z_score|`` desc；z 相同时用 ``|residual|`` desc；
    都相同则用 ``(department_code, disease_icd10, month, indicator)``
    字典序升序保证稳定（避免 set 排重的随机性）。
    """

    level_score = -({"high": 3, "med": 2, "low": 1}.get(row.priority or "", 0))
    abs_z = -_safe_abs_z(row)
    abs_resid = -(abs(row.residual) if row.residual is not None else 0.0)
    stable = (
        row.department_code or "",
        row.disease_icd10 or "",
        row.month or "",
        row.indicator or "",
    )
    return (level_score, abs_z, abs_resid, stable)


def top_n_by_priority(
    residuals: Iterable[ResidualRow],
    n: int = DEFAULT_TOP_N,
    *,
    level: Optional[str] = None,
) -> list[ResidualRow]:
    """取前 ``n`` 条残差行。

    排序规则：

    1. 优先级档：``high`` > ``med`` > ``low``；
    2. 同档内按 ``|z_score|`` 降序；
    3. ``|z_score|`` 相同时按 ``|residual|`` 降序；
    4. 全相等时按 ``(dept, disease, month, indicator)`` 字典序升序保证稳定。

    Parameters
    ----------
    residuals
        任意可迭代 ``ResidualRow``。
    n
        返回前 ``n`` 条；``n <= 0`` 返回空列表；``n`` 大于输入长度时返回全部。
    level
        可选过滤：仅取 ``{high, med, low}`` 之一档；``None`` 表示不筛选。

    Returns
    -------
    list[ResidualRow]
        新列表（原列表顺序不变动）。
    """

    if n <= 0:
        return []

    rows = list(residuals)
    # 先补齐 priority（可能 in-place 写）
    for r in rows:
        _ensure_priority(r)

    if level is not None:
        rows = [r for r in rows if r.priority == level]

    rows.sort(key=_sort_key)

    return rows[:n]


def build_report_paragraph(view: SummaryView) -> str:
    """把摘要视图渲染成可粘贴进医务月报的一段中文。

    风格固定：``本月共 N 条残差，其中 high X 条、med Y 条、low Z 条``。
    """

    counts = view.counts
    return (
        f"本月共 {view.total} 条残差，其中 "
        f"high {counts.get(HIGH, 0)} 条、"
        f"med {counts.get(MED, 0)} 条、"
        f"low {counts.get(LOW, 0)} 条。"
    )


__all__ = [
    "PRIORITY_KEYS",
    "DEFAULT_TOP_N",
    "SummaryView",
    "summarize_residuals",
    "summarize_counts",
    "top_n_by_priority",
    "build_report_paragraph",
]