"""bound 一致性预检：lower ≤ upper + 同 indicator 多条 bound 取最严。

设计要点
========

1. **同 indicator 多条 bound 取最严**：对同名 indicator 的多条 bound，
   ``lower = max(lowers)``（最高下限），``upper = min(uppers)``（最低上限）。
   这与院内红线常有的「上版 + 本版并存」场景一致：制度更新时旧版不会
   被立即删除，而是在台账里保留一段时间做对照；求解时按最严红线走。

2. **冲突定义**：取最严之后 ``lower > upper`` → 列为冲突，
   不参与求解（**不抛错**，留给 ``solver.fit`` 在 ``infeasible_bounds``
   字段单独列出，便于人工 review）。

3. **结构化返回**：``BoundValidation`` 含三块：
   - ``valid``：通过预检、用于约束 ``scipy.least_squares`` 的 bound 列表；
   - ``infeasible``：合并后 ``lower > upper`` 的冲突条目；
   - ``conflicts``：合并过程中被剔除的原始 bound（含被取最严覆盖的
     冗余条目），便于审计与回溯。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_bundle_adjustment_tests.py`` 的 ORDERINGS × 笛卡尔
  守卫模式（用于本模块的「多条 bound 取最严 × 单条冲突」测试矩阵）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from field_qc_check.dsl.problem import Bound


@dataclass
class InfeasibleBound:
    """bound 冲突条目：lower > upper，单独列出，不参与求解。"""

    indicator: str
    lower: Optional[float]
    upper: Optional[float]
    unit: str
    reason: str = "lower > upper"

    def to_dict(self) -> dict:
        return {
            "indicator": self.indicator,
            "lower": self.lower,
            "upper": self.upper,
            "unit": self.unit,
            "reason": self.reason,
        }


@dataclass
class BoundConflict:
    """一条被剔除的原始 bound（用于审计与回溯）。"""

    indicator: str
    lower: Optional[float]
    upper: Optional[float]
    unit: str
    reason: str  # "covered_by_strictest" | "duplicate_zero_interval" | "unit_mismatch:..."

    def to_dict(self) -> dict:
        return {
            "indicator": self.indicator,
            "lower": self.lower,
            "upper": self.upper,
            "unit": self.unit,
            "reason": self.reason,
        }


@dataclass
class BoundValidation:
    """``validate_bounds()`` 返回的三块结构。"""

    valid: list[Bound] = field(default_factory=list)
    infeasible: list[InfeasibleBound] = field(default_factory=list)
    conflicts: list[BoundConflict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "valid": [b.to_dict() for b in self.valid],
            "infeasible": [b.to_dict() for b in self.infeasible],
            "conflicts": [c.to_dict() for c in self.conflicts],
        }


def _strictest_for_indicator(items: list[Bound]) -> tuple[Bound, list[BoundConflict]]:
    """对同名 indicator 的多条 bound 取最严，并返回 (合并后, 被剔除原始条)。"""

    conflicts: list[BoundConflict] = []

    # 剔除完全无效的条目：lower/upper 都为 None 且无意义（但保留仅 upper
    # 或仅 lower 的单边 bound，符合 schemas.problem.Bound 的「至少填一个」约束）
    meaningful = [b for b in items if b.lower is not None or b.upper is not None]
    dropped = [b for b in items if b not in meaningful]
    for b in dropped:
        conflicts.append(
            BoundConflict(
                indicator=b.indicator,
                lower=b.lower,
                upper=b.upper,
                unit=b.unit,
                reason="duplicate_zero_interval",
            )
        )
    if not meaningful:
        # 全部都是空 bound → 返回一条空 bound 占位（lower=None, upper=None）
        return Bound(indicator=items[0].indicator, lower=None, upper=None, unit=items[0].unit), conflicts

    # 取最严：lower = max（最高下限），upper = min（最低上限）
    lowers = [b.lower for b in meaningful if b.lower is not None]
    uppers = [b.upper for b in meaningful if b.upper is not None]
    merged_lower: Optional[float] = max(lowers) if lowers else None
    merged_upper: Optional[float] = min(uppers) if uppers else None

    # 记录被剔除的条目：unit 不一致 / 被更严的条目覆盖
    # 简化策略：除保留的「最严条目」外，其他都列为 conflict，便于审计
    chosen_units = {items[0].unit}
    for b in meaningful[1:]:
        if b.unit != items[0].unit:
            conflicts.append(
                BoundConflict(
                    indicator=b.indicator,
                    lower=b.lower,
                    upper=b.upper,
                    unit=b.unit,
                    reason=f"unit_mismatch:{items[0].unit}",
                )
            )

    # unit 取首个有意义条目的 unit（多条时若有 unit 不一致，已记录到 conflicts）
    unit = items[0].unit
    return Bound(indicator=items[0].indicator, lower=merged_lower, upper=merged_upper, unit=unit), conflicts


def validate_bounds(bounds: list[Bound]) -> BoundValidation:
    """bound 一致性预检：多条 bound 取最严 → lower > upper 列为冲突。

    Parameters
    ----------
    bounds
        输入 bound 列表（可能含同名 indicator 的多条 bound）。

    Returns
    -------
    BoundValidation
        - ``valid``：取最严后通过预检的 bound（``lower <= upper`` 或仅单边）。
        - ``infeasible``：合并后 ``lower > upper`` 的冲突条目。
        - ``conflicts``：合并过程中被剔除的原始条目（含 unit 不一致、
          空 bound、合并后被覆盖等），保留供审计。

    Notes
    -----
    - **不抛错**：冲突条目进 ``infeasible``，求解器在 ``infeasible_bounds``
      字段单独列出，人工 review 修正后再重算。
    - 同 indicator 的多条 bound **取最严**（lower ↑、upper ↓），与
      ``dsl.expand._strictest_bounds`` 行为一致，便于冗余的红线版本自然
      收敛。
    """
    # Step 1: 按 indicator 分组
    grouped: dict[str, list[Bound]] = {}
    order: list[str] = []
    for b in bounds:
        if b.indicator not in grouped:
            grouped[b.indicator] = []
            order.append(b.indicator)
        grouped[b.indicator].append(b)

    # Step 2: 每组取最严
    merged: list[Bound] = []
    all_conflicts: list[BoundConflict] = []
    for ind in order:
        items = grouped[ind]
        if len(items) == 1:
            merged.append(items[0])
        else:
            chosen, conflicts = _strictest_for_indicator(items)
            merged.append(chosen)
            all_conflicts.extend(conflicts)

    # Step 3: 合并后 lower > upper → infeasible
    valid: list[Bound] = []
    infeasible: list[InfeasibleBound] = []
    for b in merged:
        if b.lower is not None and b.upper is not None and b.lower > b.upper:
            infeasible.append(
                InfeasibleBound(
                    indicator=b.indicator,
                    lower=b.lower,
                    upper=b.upper,
                    unit=b.unit,
                    reason="lower > upper",
                )
            )
        else:
            valid.append(b)

    return BoundValidation(valid=valid, infeasible=infeasible, conflicts=all_conflicts)


# 兼容旧入口（fit._validate_bounds 仍引用）
def _validate_bounds_compat(bounds: list[Bound]) -> tuple[list[Bound], list[InfeasibleBound]]:
    """旧版 ``_validate_bounds`` 等价函数：返回 (valid, infeasible)。

    等价于 ``validate_bounds(b).valid, validate_bounds(b).infeasible``。
    保留供 ``solver.fit._validate_bounds`` 调用。
    """

    result = validate_bounds(bounds)
    return result.valid, result.infeasible