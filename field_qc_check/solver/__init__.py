"""核心拟合求解器 + 残差归因 + 分块并行。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_bundle_adjustment_tests.py`` 的 ORDERINGS ×
  THREAD_CONFIGS × SOLVER_CONFIGS 笛卡尔守卫模式（用于后续 priority /
  partition 的测试矩阵）；
- ``源仓库/partitioned_matrix_view_template.py`` 的工厂条件分发
  + 制品输出（用于按 policy_version 选 baseline 策略）。

落地：
- ``fit.solve(problem, weights)`` 把 Problem 喂给 ``scipy.optimize.least_squares``，
  得出每条 indicator 的最优 baseline（参数），回收 (observed - baseline_fit) 残差。
- ``residual.build_residual_table()`` 从 SolverResult + Problem 拼出
  ResidualRow 列表（含 z_score、bound_violated、priority 占位）。
- ``partition.solve_partitioned()`` 按 ``(dept, disease)`` 分块独立求解
  并合并残差，规模放大场景下用。
- ``_naive`` 提供一个**中位数 baseline + 简单差值**的基线实现，供对照测试。
"""

from __future__ import annotations

from field_qc_check.solver.fit import (
    SolverResult,
    InfeasibleBound,
    solve,
)
from field_qc_check.solver.residual import (
    ResidualRow,
    build_residual_table,
)
from field_qc_check.solver.partition import (
    partition_by_dept_disease,
    solve_partitioned,
    reconstruct_filtered_problem,
)
from field_qc_check.solver.bounds import (
    BoundValidation,
    BoundConflict,
    validate_bounds,
)
from field_qc_check.solver.baseline import (
    BaselineMap,
    BaselineInput,
    rolling_baseline,
)
from field_qc_check.solver.weight import (
    OBSERVED_WEIGHT,
    UNOBSERVED_WEIGHT,
    MIN_WEIGHT,
    MAX_WEIGHT,
    WeightInput,
    WeightMap,
    compute_weights,
    compute_weight_map,
    validate_weight,
)
from field_qc_check.solver.summary import (
    PRIORITY_KEYS,
    DEFAULT_TOP_N,
    SummaryView,
    summarize_residuals,
    summarize_counts,
    top_n_by_priority,
    build_report_paragraph,
)
from field_qc_check.solver._naive import (
    DEFAULT_NEUTRAL,
    naive_baselines,
    naive_residuals,
    naive_solve,
    top_n_keys,
    top_n_overlap_ratio,
)

__all__ = [
    "SolverResult",
    "InfeasibleBound",
    "ResidualRow",
    "solve",
    "build_residual_table",
    "partition_by_dept_disease",
    "solve_partitioned",
    "reconstruct_filtered_problem",
    "BoundValidation",
    "BoundConflict",
    "validate_bounds",
    "BaselineMap",
    "BaselineInput",
    "rolling_baseline",
    "OBSERVED_WEIGHT",
    "UNOBSERVED_WEIGHT",
    "MIN_WEIGHT",
    "MAX_WEIGHT",
    "WeightInput",
    "WeightMap",
    "compute_weights",
    "compute_weight_map",
    "validate_weight",
    "PRIORITY_KEYS",
    "DEFAULT_TOP_N",
    "SummaryView",
    "summarize_residuals",
    "summarize_counts",
    "top_n_by_priority",
    "build_report_paragraph",
    "DEFAULT_NEUTRAL",
    "naive_baselines",
    "naive_residuals",
    "naive_solve",
    "top_n_keys",
    "top_n_overlap_ratio",
]