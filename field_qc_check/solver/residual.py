"""残差表生成器：从 SolverResult + Problem 拼出 ResidualRow 列表。

每条 ``ResidualRow`` 字段：

- ``run_id``：由 ledger 写入（此处为 None 占位）
- ``department_code`` / ``department_name`` / ``disease_icd10`` / ``month``
- ``indicator``
- ``observed`` / ``baseline``（拟合后的）
- ``residual`` = observed - baseline
- ``z_score``：同 (indicator, department_code) 内的标准化残差
  = (observed - baseline) / σ(同 indicator 同 dept 历史 observed)
- ``bound_violated``：observed 是否越过对应 indicator 的 bound
- ``priority``：留空（priority 规则在 task 7 由 ``priority.rank`` 填）
- ``unobserved``：原 flag
- ``policy_version`` / ``source``

z_score 用同 (indicator, department_code) 内所有 **observed** 残差的标准差
归一化；标准差 < ε 时退化为绝对残差值（避免除 0）。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Optional

from field_qc_check.dsl.problem import (
    Bound,
    Problem,
    ResidualBlock,
    ResidualKey,
)
from field_qc_check.solver.fit import SolverResult


# 防止除 0 的下限
Z_SCORE_EPS = 1e-6


@dataclass
class ResidualRow:
    """残差表的一行（供 CSV / Excel / Web 看板复用）。"""

    run_id: Optional[str] = None
    department_code: str = ""
    department_name: str = ""
    disease_icd10: str = ""
    month: str = ""
    indicator: str = ""
    observed: Optional[float] = None
    baseline: Optional[float] = None
    residual: Optional[float] = None
    z_score: Optional[float] = None
    priority: Optional[str] = None
    bound_violated: bool = False
    unobserved: bool = False
    policy_version: Optional[str] = None
    source: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _safe_std(values: list[float]) -> float:
    """样本标准差；空 / 全相同值退化为 0。"""

    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(var)


def _std_per_group(
    problem: Problem,
) -> dict[tuple[str, str], float]:
    """同 (indicator, department_code) 内 observed 值的标准差。"""

    groups: dict[tuple[str, str], list[float]] = {}
    for r in problem.residuals:
        if r.observed is None or r.unobserved:
            continue
        key = (r.indicator, r.department_code)
        groups.setdefault(key, []).append(float(r.observed))
    return {k: _safe_std(v) for k, v in groups.items()}


def _check_bound_violation(observed: Optional[float], bounds: list[Bound]) -> bool:
    """observed 是否越过 indicator 的 bound（任一即算越界）。"""

    if observed is None:
        return False
    for b in bounds:
        if b.lower is not None and observed < b.lower:
            return True
        if b.upper is not None and observed > b.upper:
            return True
    return False


def build_residual_table(
    solver_result: SolverResult,
    problem: Problem,
    *,
    run_id: Optional[str] = None,
) -> list[ResidualRow]:
    """从 SolverResult + Problem 拼残差表。

    Parameters
    ----------
    solver_result
        ``fit.solve`` 的返回值。
    problem
        同一份 Problem（用于查 source / policy_version / bounds）。
    run_id
        由 ledger 写入；本函数可填可空。
    """

    std_map = _std_per_group(problem)
    # 按 indicator 索引 bounds
    bounds_by_ind: dict[str, list[Bound]] = {}
    for b in problem.bounds:
        bounds_by_ind.setdefault(b.indicator, []).append(b)

    rows: list[ResidualRow] = []
    for r in problem.residuals:
        # baseline：用 fitted_per_block（每块对应 indicator 最优 baseline）
        fitted = solver_result.fitted_per_block.get(r.key())
        baseline = fitted if fitted is not None else r.baseline

        # residual = observed - baseline；unobserved → 残差 0
        if r.observed is None or r.unobserved:
            residual: Optional[float] = 0.0
            z_score: Optional[float] = 0.0
        else:
            residual = float(r.observed) - float(baseline) if baseline is not None else None
            std = std_map.get((r.indicator, r.department_code), 0.0)
            if residual is not None and std > Z_SCORE_EPS:
                z_score = residual / std
            elif residual is not None:
                z_score = residual  # 标准差过小 → 用绝对残差
            else:
                z_score = None

        # bound violation：用 observed 跟 bounds 对照
        bound_violated = _check_bound_violation(r.observed, bounds_by_ind.get(r.indicator, []))

        rows.append(
            ResidualRow(
                run_id=run_id,
                department_code=r.department_code,
                department_name=r.department_name,
                disease_icd10=r.disease_icd10,
                month=r.month,
                indicator=r.indicator,
                observed=r.observed,
                baseline=baseline,
                residual=residual,
                z_score=z_score,
                priority=None,  # task 7 由 priority.rank 填
                bound_violated=bound_violated,
                unobserved=r.unobserved,
                policy_version=r.policy_version,
                source=r.source,
            )
        )

    return rows
