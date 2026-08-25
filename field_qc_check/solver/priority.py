"""优先级规则引擎：给 ``ResidualRow`` 打 high / med / low。

设计要点
========

**优先级语义**（质控科员 + 医务科月报语境）：

- ``high``：当月必须进整改清单，纳入质控会议讨论；
- ``med``：观察项，纳入下月追踪；
- ``low``：仅留底，不主动上报。

**规则顺序**（自上而下短路求值）：

1. ``bound_violated`` → ``high``（制度红线越界强制升级）
2. ``unobserved`` → 在原始级别上**降一档**（low 不再降，保留 low）
3. ``|z_score| >= 2`` → ``high``
4. ``|z_score| >= 1`` → ``med``
5. 否则 → ``low``

参考来源（仅作模式证据，禁写 README）：
``源仓库/generate_bundle_adjustment_tests.py`` 的 ORDERINGS ×
THREAD_CONFIGS × SOLVER_CONFIGS 笛卡尔守卫模式（用于测试矩阵，见
``tests/test_priority.py``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from field_qc_check.solver.residual import ResidualRow


# 公开优先级标签常量（避免字符串散落）
HIGH = "high"
MED = "med"
LOW = "low"

LEVEL_ORDER = {HIGH: 2, MED: 1, LOW: 0}


def _safe_abs_z(row: ResidualRow) -> float:
    """``|z_score|``；z_score 为 None / NaN → 0.0。"""

    z = row.z_score
    if z is None:
        return 0.0
    try:
        # 兼容 nan/inf
        if z != z or z in (float("inf"), float("-inf")):
            return 0.0
        return abs(float(z))
    except (TypeError, ValueError):
        return 0.0


def _level_for_z(z_abs: float) -> str:
    """``|z_score|`` → 基础级别（未考虑 bound / unobserved）。"""

    if z_abs >= 2.0:
        return HIGH
    if z_abs >= 1.0:
        return MED
    return LOW


def _downgrade(level: str) -> str:
    """降一档；``low`` 不再降。"""

    if level == HIGH:
        return MED
    return LOW


@dataclass(frozen=True)
class PriorityRule:
    """单条优先级规则：``pred(row) -> bool``；命中 → ``level``。

    字段
    ----
    name
        规则名（供调试 + 规则列表可读）。
    pred
        谓词；返回 True 视为命中。
    level
        命中后赋的优先级标签。
    note
        简短中文说明（供审计 / 日志）。
    """

    name: str
    pred: Callable[[ResidualRow], bool]
    level: str
    note: str = ""

    def match(self, row: ResidualRow) -> bool:
        try:
            return bool(self.pred(row))
        except Exception:
            # 异常（如 z_score 不可解析）→ 不命中
            return False


# 规则列表（顺序敏感，自上而下短路求值）
PRIORITY_RULES: list[PriorityRule] = [
    PriorityRule(
        name="bound_violated_force_high",
        pred=lambda r: bool(r.bound_violated),
        level=HIGH,
        note="制度红线越界 → 强制 high",
    ),
    PriorityRule(
        name="z_score_ge_2",
        pred=lambda r: _safe_abs_z(r) >= 2.0,
        level=HIGH,
        note="|z| ≥ 2 → high",
    ),
    PriorityRule(
        name="z_score_ge_1",
        pred=lambda r: _safe_abs_z(r) >= 1.0,
        level=MED,
        note="|z| ≥ 1 → med",
    ),
]


def base_level(row: ResidualRow) -> str:
    """规则列表的基础级别（不应用 unobserved 降档）。"""

    for rule in PRIORITY_RULES:
        if rule.match(row):
            return rule.level
    return LOW


def rank(row: ResidualRow) -> str:
    """给 ``ResidualRow`` 打最终优先级。

    处理顺序：

    1. 若 ``bound_violated`` → ``high``（强制升级）
    2. 否则按 ``PRIORITY_RULES`` 求基础级别
    3. 若 ``unobserved`` → 降一档（``low`` 不再降）
    4. 否则 → 基础级别
    """

    if row.bound_violated:
        # 制度红线越界无条件升级；缺字段也不降档
        return HIGH

    base = base_level(row)

    if row.unobserved:
        return _downgrade(base)

    return base


def rank_many(rows: list[ResidualRow]) -> list[ResidualRow]:
    """批量打优先级（in-place 写回 ``row.priority``）；返回同一列表。"""

    for r in rows:
        r.priority = rank(r)
    return rows


def priority_counts(rows: list[ResidualRow]) -> dict[str, int]:
    """按优先级统计行数。"""

    out = {HIGH: 0, MED: 0, LOW: 0}
    for r in rows:
        level = r.priority if r.priority in out else rank(r)
        out[level] += 1
    return out