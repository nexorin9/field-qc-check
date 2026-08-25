"""按 ``(department_code, disease_icd10)`` 分块独立求解，合并残差。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/partitioned_matrix_view_template.py`` 的工厂条件分发 +
  制品输出；
- ``源仓库/generate_template_specializations.py`` 的 SPECIALIZATIONS
  元组 → 制品模式。

设计要点
========

**分块粒度**：按 ``(department_code, disease_icd10)`` 二元组切分
``ResidualBlock``；每个分块 Problem 包含该二元组命中的所有残差行，
并把 ``bounds`` / ``weights`` 过滤到分块用到的 indicator 子集。

**每块独立求解**：每个分块独立跑 ``solve()``（参数空间 = 该块的
indicator 集合），因此各块的最优 baseline **互不相等**——这是分块
并行化的语义基础（区别于「全局单块 + shared 指示参数」）。

**审计**：每个分块保留 ``problem_hash``（= sha256(canonical_json(sub_problem))）；
该 hash 与「原 Problem 过滤到该分块字段后哈希」一致（同一 meta 子集
+ 同一 residuals / bounds / weights），可重放。

**合并**：残差表按 ``(dept, disease, month, indicator)`` 排序拼接；
``fitted_baselines`` 用 ``"{dept}/{disease}/{indicator}"`` 复合键避免
跨块冲突。

调用链（adapt 领养）：
    Problem → partition_by_dept_disease() → dict[key, sub_Problem]
    sub_Problem → solve() → SolverResult → build_residual_table() → ResidualRow
    所有块 ResidualRow 拼接 + SolverResult.fitted_baselines 复合键化
"""

from __future__ import annotations

import concurrent.futures
from typing import Optional

from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
)
from field_qc_check.solver.fit import InfeasibleBound, SolverResult, solve
from field_qc_check.solver.residual import ResidualRow, build_residual_table


def partition_by_dept_disease(
    problem: Problem,
) -> dict[tuple[str, str], Problem]:
    """按 ``(department_code, disease_icd10)`` 把 Problem 分块。

    每个分块：
    - ``residuals`` = 原 Problem 中 ``(dept, disease)`` 命中的子集；
    - ``bounds`` = 过滤到该分块用到的 indicator 子集（独立 Bound 实例）；
    - ``weights`` = 过滤到该分块的 residual key 子集；
    - ``parameters`` = 指示基段（每 indicator 一个 ParameterBlock）；
    - ``meta`` = 原 meta + ``block_id`` + ``parent_problem_hash`` +
      ``partition_mode``。

    Returns
    -------
    dict[(dept, disease), sub_Problem]
        按 (dept, disease) 字典序排序的输出。
    """

    blocks_residuals: dict[tuple[str, str], list[ResidualBlock]] = {}
    for r in problem.residuals:
        key = (r.department_code, r.disease_icd10)
        blocks_residuals.setdefault(key, []).append(r)

    parent_hash = problem.problem_hash()
    out: dict[tuple[str, str], Problem] = {}

    for key in sorted(blocks_residuals.keys()):
        rs = blocks_residuals[key]
        inds = sorted({r.indicator for r in rs})
        inds_set = set(inds)

        # 过滤 bounds 到分块用到的 indicator
        block_bounds: list[Bound] = [
            Bound(
                indicator=b.indicator,
                lower=b.lower,
                upper=b.upper,
                unit=b.unit,
            )
            for b in problem.bounds
            if b.indicator in inds_set
        ]

        # 过滤 weights 到分块的 residual key
        block_weights: dict[tuple[str, str, str, str], float] = {}
        for r in rs:
            w = problem.weights.get(r.key())
            if w is None:
                w = 1.0
            block_weights[r.key()] = float(w)

        out[key] = Problem(
            parameters=[ParameterBlock(indicator=ind) for ind in inds],
            bounds=block_bounds,
            residuals=rs,
            weights=block_weights,
            meta={
                **problem.meta,
                "block_id": f"{key[0]}/{key[1]}",
                "parent_problem_hash": parent_hash,
                "partition_mode": "by_dept_disease",
            },
        )
    return out


def solve_partitioned(
    problem: Problem,
    *,
    max_workers: Optional[int] = 4,
    max_nfev: int = 200,
) -> tuple[list[ResidualRow], SolverResult, dict[tuple[str, str], str]]:
    """按 ``(dept, disease)`` 分块独立求解，合并残差。

    Parameters
    ----------
    problem
        完整的运行时 Problem。
    max_workers
        并发线程数；``None`` 或 ``<=1`` 或块数 <= 1 → 顺序执行。
    max_nfev
        每块 least_squares 最大函数评估次数。

    Returns
    -------
    merged_rows
        所有分块的 ResidualRow，按 ``(dept, disease, month, indicator)`` 排序。
    merged_solver_result
        合并后的 SolverResult；``fitted_baselines`` 用
        ``"{dept}/{disease}/{indicator}"`` 复合键避免跨块冲突。
    block_hashes
        ``{block_key: sub_problem_hash}``，审计用。
    """

    blocks = partition_by_dept_disease(problem)
    block_hashes: dict[tuple[str, str], str] = {
        k: p.problem_hash() for k, p in blocks.items()
    }

    keys_sorted = sorted(blocks.keys())

    def solve_one(key: tuple[str, str]) -> tuple[list[ResidualRow], SolverResult]:
        sub = blocks[key]
        sr = solve(sub, max_nfev=max_nfev)
        rows = build_residual_table(sr, sub)
        return rows, sr

    per_key: dict[tuple[str, str], tuple[list[ResidualRow], SolverResult]] = {}

    if max_workers is None or max_workers <= 1 or len(blocks) <= 1:
        for k in keys_sorted:
            per_key[k] = solve_one(k)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(solve_one, k): k for k in keys_sorted}
            for fut in concurrent.futures.as_completed(futures):
                k = futures[fut]
                per_key[k] = fut.result()

    # 合并残差表
    merged_rows: list[ResidualRow] = []
    for k in keys_sorted:
        rows, _ = per_key[k]
        merged_rows.extend(rows)
    merged_rows.sort(
        key=lambda r: (r.department_code, r.disease_icd10, r.month, r.indicator)
    )

    # 合并 SolverResult.fitted_baselines（复合键避免跨块冲突）
    merged_baselines: dict[str, float] = {}
    merged_infeasible: list[InfeasibleBound] = []
    n_observed_total = 0
    for k in keys_sorted:
        _, sr = per_key[k]
        for ind, val in sr.fitted_baselines.items():
            merged_baselines[f"{k[0]}/{k[1]}/{ind}"] = val
        merged_infeasible.extend(sr.infeasible_bounds)
        n_observed_total += int(sr.meta.get("n_observed", 0))

    merged_solver = SolverResult(
        fitted_baselines=merged_baselines,
        fitted_per_block={},
        infeasible_bounds=merged_infeasible,
        indicators=[],
        status=0,
        message="partitioned solve",
        meta={
            "mode": "partitioned",
            "n_blocks": len(blocks),
            "n_observed": n_observed_total,
            "policy_version": problem.meta.get("policy_version"),
            "bounds_strategy": problem.meta.get("bounds_strategy"),
        },
    )

    return merged_rows, merged_solver, block_hashes


def reconstruct_filtered_problem(
    problem: Problem,
    block_key: tuple[str, str],
) -> Problem:
    """审计 helper：把原 Problem 过滤到指定 ``(dept, disease)`` 块，
    重建一个不含 partition 元信息的 Problem。

    用于与 ``partition_by_dept_disease()[block_key].problem_hash()`` 做
    一致性校验时，剥掉 ``block_id`` / ``parent_problem_hash`` /
    ``partition_mode`` 三个差异字段。

    Returns
    -------
    Problem
        字段值与分块一致但 ``meta`` 仅含原 meta 的 Problem 副本。
    """

    rs_filtered = [
        r for r in problem.residuals if (r.department_code, r.disease_icd10) == block_key
    ]
    inds = sorted({r.indicator for r in rs_filtered})
    inds_set = set(inds)
    return Problem(
        parameters=[ParameterBlock(indicator=ind) for ind in inds],
        bounds=[
            Bound(
                indicator=b.indicator,
                lower=b.lower,
                upper=b.upper,
                unit=b.unit,
            )
            for b in problem.bounds
            if b.indicator in inds_set
        ],
        residuals=rs_filtered,
        weights={
            r.key(): float(problem.weights.get(r.key(), 1.0)) for r in rs_filtered
        },
        meta=dict(problem.meta),
    )


__all__ = [
    "partition_by_dept_disease",
    "solve_partitioned",
    "reconstruct_filtered_problem",
]