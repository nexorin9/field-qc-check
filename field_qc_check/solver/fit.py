"""核心求解器：把声明式 Problem 喂给 ``scipy.optimize.least_squares``。

设计要点
========

**参数**：每个 indicator 一个 baseline 参数 ``x[i]``。

**残差函数**：对每条 ``ResidualBlock``：

- 若 ``observed`` 为 None / unobserved / 权重 0 → 残差 = 0（不参与拟合）
- 否则 → 残差 = ``weight * (observed - x[indicator_index])``

这样 scipy 求解的目标 = ``0.5 * sum(weight^2 * (observed - x)^2)``，本质是
**带可信度加权的指示级最优 baseline**（即加权最小二乘均值）。

**bound**：每个参数 ``x[i]`` 受 policy 红线约束（``lower`` / ``upper``）。
``lower > upper`` 的冲突 bound 被列入 ``infeasible_bounds``，**不参与**求解
（不抛错）。

**unobserved**：weight=0 → 残差=0，对最终解无影响（但保留在 ResidualRow 列表里）。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_bundle_adjustment_tests.py`` 的
  ORDERINGS × THREAD_CONFIGS × SOLVER_CONFIGS 笛卡尔守卫模式（用于
  priority/partition 的测试矩阵）；
- ``源仓库/partitioned_matrix_view_template.py`` 的工厂条件分发
  模式（用于 baseline 策略切换）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from scipy.optimize import least_squares

from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
    ResidualKey,
)
from field_qc_check.solver.bounds import InfeasibleBound, validate_bounds


@dataclass
class SolverResult:
    """least_squares 求解结果 + 元信息。"""

    # 最优参数（按 indicators 排序）：x[i] = indicator_i 的最优 baseline
    fitted_baselines: dict[str, float] = field(default_factory=dict)
    # 每条 ResidualBlock 的拟合 baseline（写回 .baseline）
    fitted_per_block: dict[ResidualKey, float] = field(default_factory=dict)
    # 求解器信息
    cost: float = 0.0
    optimality: float = 0.0
    nfev: int = 0
    status: int = -1
    message: str = ""
    # infeasible 冲突 bound（未参与求解）
    infeasible_bounds: list[InfeasibleBound] = field(default_factory=list)
    # 指标列表（与 fitted_baselines 键顺序一致）
    indicators: list[str] = field(default_factory=list)
    # 元信息
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "fitted_baselines": self.fitted_baselines,
            "cost": self.cost,
            "optimality": self.optimality,
            "nfev": self.nfev,
            "status": self.status,
            "message": self.message,
            "infeasible_bounds": [b.to_dict() for b in self.infeasible_bounds],
            "indicators": list(self.indicators),
            "meta": self.meta,
        }


def _validate_bounds(bounds: list[Bound]) -> tuple[list[Bound], list[InfeasibleBound]]:
    """bound 一致性预检（兼容旧入口）：委托给 ``solver.bounds.validate_bounds``。

    等价于 ``validate_bounds(b).valid, validate_bounds(b).infeasible``。
    完整返回（含 conflicts）请直接调用
    ``field_qc_check.solver.bounds.validate_bounds``。
    """

    result = validate_bounds(list(bounds))
    return result.valid, result.infeasible


def _initial_baselines(
    problem: Problem, indicators: list[str]
) -> dict[str, float]:
    """x0：优先用 problem.residuals 里已有的 rolling baseline，否则用观测均值。"""
    x0: dict[str, float] = {}
    for ind in indicators:
        # 优先：用首批非 unobserved 且带 baseline 的残差行
        for r in problem.residuals:
            if r.indicator == ind and r.baseline is not None and not r.unobserved:
                x0[ind] = float(r.baseline)
                break
        else:
            # 回退：observed 的算术均值
            obs = [
                float(r.observed)
                for r in problem.residuals
                if r.indicator == ind and r.observed is not None and not r.unobserved
            ]
            x0[ind] = float(np.mean(obs)) if obs else 0.0
    return x0


def solve(
    problem: Problem,
    weights: Optional[dict[ResidualKey, float]] = None,
    *,
    max_nfev: int = 200,
) -> SolverResult:
    """求解 Problem，输出 SolverResult。

    Parameters
    ----------
    problem
        已通过 ``build_problem`` / ``build_factory_dispatch`` 构造的运行时制品。
    weights
        覆盖 problem.weights 的可信度字典；None 表示用 problem.weights。
    max_nfev
        最大函数评估次数，least_squares 收敛不到就退出。

    Returns
    -------
    SolverResult
        含 fitted_baselines（指示级最优 baseline）+ infeasible_bounds（冲突 bound）。
    """
    if not problem.residuals:
        return SolverResult(
            fitted_baselines={},
            infeasible_bounds=[],
            indicators=[],
            status=0,
            message="empty problem",
            meta={"n_residuals": 0},
        )

    # Step 1: bound 一致性预检
    valid_bounds, infeasible_bounds = _validate_bounds(list(problem.bounds))

    # Step 2: indicators（参数维度，按名字排序保证稳定）
    indicators = sorted({b.indicator for b in valid_bounds} | {r.indicator for r in problem.residuals})
    if not indicators:
        # 没有 bound 也没 indicator → 空结果
        return SolverResult(
            fitted_baselines={},
            infeasible_bounds=infeasible_bounds,
            indicators=[],
            status=0,
            message="no indicators",
            meta={"n_residuals": len(problem.residuals)},
        )
    indicator_index = {ind: i for i, ind in enumerate(indicators)}
    n_params = len(indicators)

    # Step 3: x0（初始 baseline）—— clip 到 bound 区间，
    # 防止分块求解时块内均值越过政策红线（全局求解时由全局均值拉回，
    # 分块后局部均值可能出界）
    init = _initial_baselines(problem, indicators)
    x0 = np.array([init[ind] for ind in indicators], dtype=float)
    lower_arr_init = np.array(
        [
            next((b.lower for b in valid_bounds if b.indicator == ind), None)
            for ind in indicators
        ],
        dtype=float,
    )
    upper_arr_init = np.array(
        [
            next((b.upper for b in valid_bounds if b.indicator == ind), None)
            for ind in indicators
        ],
        dtype=float,
    )
    lower_arr_init = np.where(np.isnan(lower_arr_init), -np.inf, lower_arr_init)
    upper_arr_init = np.where(np.isnan(upper_arr_init), np.inf, upper_arr_init)
    x0 = np.clip(x0, lower_arr_init, upper_arr_init)

    # Step 4: bound 数组
    lower_arr = np.array(
        [
            next((b.lower for b in valid_bounds if b.indicator == ind), None)
            for ind in indicators
        ],
        dtype=float,
    )
    upper_arr = np.array(
        [
            next((b.upper for b in valid_bounds if b.indicator == ind), None)
            for ind in indicators
        ],
        dtype=float,
    )
    # NaN 替换为 ±inf（scipy 要求）
    lower_arr = np.where(np.isnan(lower_arr), -np.inf, lower_arr)
    upper_arr = np.where(np.isnan(upper_arr), np.inf, upper_arr)

    # Step 5: 残差函数
    weight_map = weights if weights is not None else dict(problem.weights)

    # 预先算 block → indicator_index
    block_ind_idx = np.array(
        [indicator_index[r.indicator] for r in problem.residuals], dtype=int
    )
    # 预先算 observed / weight / mask
    observed_arr = np.array(
        [
            float(r.observed) if (r.observed is not None and not math.isnan(float(r.observed))) else 0.0
            for r in problem.residuals
        ],
        dtype=float,
    )
    weight_arr = np.array(
        [
            float(weight_map.get(r.key(), 0.0)) if not r.unobserved else 0.0
            for r in problem.residuals
        ],
        dtype=float,
    )
    # unobserved 行 → 残差强制 0
    unobserved_mask = np.array(
        [r.unobserved or r.observed is None for r in problem.residuals], dtype=bool
    )

    def residual_func(x: np.ndarray) -> np.ndarray:
        # 每行：weight * (observed - x[indicator])
        diff = observed_arr - x[block_ind_idx]
        res = weight_arr * diff
        res[unobserved_mask] = 0.0
        return res

    def jac_func(x: np.ndarray) -> np.ndarray:
        # J[i, j] = d(res_i) / d(x_j) = -weight_i * (block_i.indicator == j)
        n_resid = len(problem.residuals)
        J = np.zeros((n_resid, n_params), dtype=float)
        one_hot = np.zeros((n_resid, n_params), dtype=float)
        one_hot[np.arange(n_resid), block_ind_idx] = 1.0
        J = -weight_arr[:, None] * one_hot
        J[unobserved_mask, :] = 0.0
        return J

    # Step 6: 求解
    result = least_squares(
        residual_func,
        x0,
        jac=jac_func,
        bounds=(lower_arr, upper_arr),
        method="trf",
        max_nfev=max_nfev,
    )

    fitted_baselines = {ind: float(result.x[i]) for i, ind in enumerate(indicators)}

    # Step 7: fitted_per_block（每条 ResidualBlock 写回拟合 baseline）
    fitted_per_block: dict[ResidualKey, float] = {}
    for r in problem.residuals:
        fitted_per_block[r.key()] = float(result.x[indicator_index[r.indicator]])

    return SolverResult(
        fitted_baselines=fitted_baselines,
        fitted_per_block=fitted_per_block,
        cost=float(result.cost),
        optimality=float(result.optimality),
        nfev=int(result.nfev),
        status=int(result.status),
        message=str(result.message),
        infeasible_bounds=infeasible_bounds,
        indicators=indicators,
        meta={
            "n_residuals": len(problem.residuals),
            "n_observed": int((~unobserved_mask).sum()),
            "n_unobserved": int(unobserved_mask.sum()),
            "n_params": n_params,
            "n_valid_bounds": len(valid_bounds),
            "n_infeasible_bounds": len(infeasible_bounds),
            "policy_version": problem.meta.get("policy_version"),
            "bounds_strategy": problem.meta.get("bounds_strategy"),
        },
    )