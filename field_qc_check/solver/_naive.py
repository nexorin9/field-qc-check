"""基础对照实现：按 indicator 取 observed 中位数作为 baseline。

设计目的
========

**与 ``least_squares`` 同颗粒度**（每 indicator 一个 baseline），便于
**top-N 重合度对比**（spec §4 核心差异化 (b)）。

**对照语义**：

- ``least_squares`` 拟合的是「带 bound 的加权指示级最优 baseline」（理论
  上是中位数 + bound 约束 + 缺字段降权）；
- ``naive`` 只取「所有 observed 中位数」，**无权重、无 bound**。

两条路径在同一 fixture 上排序前 N 应高重合，验证 ``least_squares`` 没
有把明显的异常点错误地「拉回」到错误 baseline。

**主要用途**（供对照测试 + 历史基线回放）：

- ``naive_solve(problem)``：返回 ``SolverResult``（与 ``fit.solve`` 兼容）
- ``naive_residuals(problem)``：返回带 residual 的 ``ResidualBlock`` 列表
- ``top_n_keys(...)``：按 ``|residual|`` 排序取前 N 个 ``ResidualKey``

**产品边界**：本模块**不**输出诊疗建议、不自动签名/回写 EMR；只产出可
核对残差排名。
"""

from __future__ import annotations

from statistics import median
from typing import Optional

from field_qc_check.dsl.problem import (
    Problem,
    ResidualBlock,
    ResidualKey,
)
from field_qc_check.solver.fit import SolverResult


# 防止 median() 在空列表上抛 StatisticsError 的兜底值
DEFAULT_NEUTRAL = 0.0


def _group_observed_by_indicator(
    problem: Problem,
) -> dict[str, list[float]]:
    """按 indicator 分组 observed（跳过 unobserved / None）。"""

    groups: dict[str, list[float]] = {}
    for r in problem.residuals:
        if r.unobserved or r.observed is None:
            continue
        groups.setdefault(r.indicator, []).append(float(r.observed))
    return groups


def naive_baselines(problem: Problem) -> dict[str, float]:
    """按 indicator 取 observed 中位数 → baseline map。

    Parameters
    ----------
    problem
        已通过 ``build_problem`` / ``build_factory_dispatch`` 构造的 Problem。

    Returns
    -------
    dict[str, float]
        ``{indicator: median_observed}``；indicator 若没有任何 observed
        则用 ``DEFAULT_NEUTRAL`` 兜底（保证下游计算不抛错）。

    行为约束
    --------
    - 完全跳过 unobserved / observed=None；
    - 单条观测也用中位数（= 该观测本身）；
    - 无 bound / 无权重；
    - 不做 policy_version 锁定（baseline 即时计算，无状态）。
    """

    groups = _group_observed_by_indicator(problem)
    baselines: dict[str, float] = {}
    for ind, vals in groups.items():
        baselines[ind] = float(median(vals)) if vals else DEFAULT_NEUTRAL
    # 没 observed 的 indicator 也填兜底（保证 fitted_per_block 键齐全）
    for r in problem.residuals:
        if r.indicator not in baselines:
            baselines[r.indicator] = DEFAULT_NEUTRAL
    return baselines


def naive_residuals(problem: Problem) -> list[ResidualBlock]:
    """生成带 ``residual`` 字段的 ``ResidualBlock`` 列表（不写 z_score）。

    Parameters
    ----------
    problem
        已构造的 Problem。

    Returns
    -------
    list[ResidualBlock]
        与 ``problem.residuals`` 等长；每条 ``residual = observed - baseline``；
        unobserved / observed=None 时 residual = 0.0。

    注
    --
    - 不计算 z_score（留给 ``residual.build_residual_table`` 统一算）；
    - 不更新 ``baseline`` 字段（``baseline`` 是 rolling baseline 输入，
      本模块不动它，保留原始含义）；
    - ``priority`` / ``bound_violated`` / ``unobserved`` 字段保留原值。
    """

    baselines = naive_baselines(problem)
    out: list[ResidualBlock] = []
    for r in problem.residuals:
        baseline = baselines.get(r.indicator, DEFAULT_NEUTRAL)
        if r.unobserved or r.observed is None:
            new_residual: Optional[float] = 0.0
        else:
            new_residual = float(r.observed) - float(baseline)
        out.append(
            ResidualBlock(
                department_code=r.department_code,
                department_name=r.department_name,
                disease_icd10=r.disease_icd10,
                month=r.month,
                indicator=r.indicator,
                observed=r.observed,
                baseline=r.baseline,
                residual=new_residual,
                z_score=None,
                priority=r.priority,
                bound_violated=r.bound_violated,
                unobserved=r.unobserved,
                policy_version=r.policy_version,
                source=r.source,
            )
        )
    return out


def naive_solve(problem: Problem) -> SolverResult:
    """``SolverResult`` 兼容接口（供对照测试 + 历史回放复用）。

    Returns
    -------
    SolverResult
        - ``fitted_baselines``：每 indicator 中位数 baseline
        - ``fitted_per_block``：每条 ResidualBlock 的 baseline（中位数）
        - ``cost`` = sum(weight^2 * (observed - baseline)^2)（同颗粒度比较）
        - 其他诊断字段（status / optimality / nfev）填 0 / 占位
        - ``meta["solver"]`` = ``"naive_median"`` 便于审计区分
    """

    baselines = naive_baselines(problem)
    fitted_per_block: dict[ResidualKey, float] = {}
    for r in problem.residuals:
        fitted_per_block[r.key()] = float(baselines.get(r.indicator, DEFAULT_NEUTRAL))

    # 同颗粒度 cost：weight^2 * (observed - baseline)^2 之和
    cost = 0.0
    n_observed = 0
    n_unobserved = 0
    for r in problem.residuals:
        if r.unobserved or r.observed is None:
            n_unobserved += 1
            continue
        n_observed += 1
        baseline = float(baselines.get(r.indicator, DEFAULT_NEUTRAL))
        weight = float(problem.weights.get(r.key(), 1.0))
        diff = float(r.observed) - baseline
        cost += (weight * diff) ** 2

    return SolverResult(
        fitted_baselines={k: float(v) for k, v in baselines.items()},
        fitted_per_block=fitted_per_block,
        cost=float(cost),
        optimality=0.0,
        nfev=0,
        status=0,
        message="naive_median_baseline",
        infeasible_bounds=[],  # naive 不做 bound 校验
        indicators=sorted(baselines.keys()),
        meta={
            "solver": "naive_median",
            "n_residuals": len(problem.residuals),
            "n_observed": n_observed,
            "n_unobserved": n_unobserved,
            "n_params": len(baselines),
            "n_valid_bounds": 0,
            "n_infeasible_bounds": 0,
            "policy_version": problem.meta.get("policy_version"),
            "bounds_strategy": problem.meta.get("bounds_strategy"),
        },
    )


def top_n_keys(residuals: list[ResidualBlock], n: int = 10) -> list[ResidualKey]:
    """按 ``|residual|`` 倒序取前 N 个 ``ResidualKey``。

    Parameters
    ----------
    residuals
        带 ``residual`` 字段的 ``ResidualBlock`` 列表（来自 ``naive_residuals``
        或 ``residual.build_residual_table``）。
    n
        取前 N 个。

    Returns
    -------
    list[ResidualKey]
        按 ``|residual|`` 倒序；同 ``|residual|`` 时按 ``key()`` 字典序稳定排序。
        N > len(residuals) 时返回全部。
    """

    def _sort_key(r: ResidualBlock):
        res = abs(r.residual or 0.0)
        return (-res, r.key())

    return [r.key() for r in sorted(residuals, key=_sort_key)[:n]]


def top_n_overlap_ratio(
    keys_a: list[ResidualKey],
    keys_b: list[ResidualKey],
    *,
    n: Optional[int] = None,
) -> float:
    """两条 top-N 列表的重合度 = |交集| / N。

    Parameters
    ----------
    keys_a, keys_b
        两条按优先级排序的 ``ResidualKey`` 列表。
    n
        比较前 N 个；``None`` 时用 ``min(len(keys_a), len(keys_b))``。

    Returns
    -------
    float
        ∈ [0.0, 1.0]；任一输入为空 → 0.0。
    """

    if n is None:
        n = min(len(keys_a), len(keys_b))
    if n <= 0:
        return 0.0
    set_a = set(keys_a[:n])
    set_b = set(keys_b[:n])
    return len(set_a & set_b) / float(n)


__all__ = [
    "DEFAULT_NEUTRAL",
    "naive_baselines",
    "naive_residuals",
    "naive_solve",
    "top_n_keys",
    "top_n_overlap_ratio",
]