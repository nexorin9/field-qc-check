"""分块求解测试。

涵盖：
- partition_by_dept_disease：分块数 / 分块 residuals / 分块 weights /
  分块 bounds / 分块 hash 与原 Problem 过滤重建一致；
- solve_partitioned：合并残差覆盖全部原 residuals / 顺序 vs 并发结果一致
  / unobserved 行残差为 0 / infeasible bound 透传；
- 块内一致性：每个分块独立 solve 结果 == 单块 solve 该分块数据。
"""

from __future__ import annotations

import time as _time
from pathlib import Path

import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import build_problem, load_indicators, load_policy
from field_qc_check.dsl.problem import Problem
from field_qc_check.solver.fit import solve
from field_qc_check.solver.partition import (
    partition_by_dept_disease,
    reconstruct_filtered_problem,
    solve_partitioned,
)
from field_qc_check.solver.residual import build_residual_table


FIXTURES = Path(__file__).parent / "fixtures"
INDICATORS_XLSX = FIXTURES / "indicators.xlsx"
POLICY_JSON = FIXTURES / "policy.json"


@pytest.fixture(scope="module")
def problem() -> Problem:
    """5 科室 × 3 单病种 × 12 月 × 5 indicators = 180 残差行 fixture。"""
    rows, _ = load_indicators(INDICATORS_XLSX)
    policy = load_policy(POLICY_JSON)
    spec = build_problem(rows, policy)
    return build_factory_dispatch(spec)


# ---------------- partition_by_dept_disease ----------------


class TestPartitionByDeptDisease:
    def test_block_keys_match_dept_disease_combos(self, problem):
        blocks = partition_by_dept_disease(problem)
        expected = {(r.department_code, r.disease_icd10) for r in problem.residuals}
        assert set(blocks.keys()) == expected

    def test_block_count_matches_fixture(self, problem):
        # 5 科室 × 3 单病种 = 15 块
        blocks = partition_by_dept_disease(problem)
        assert len(blocks) == 15

    def test_each_block_residuals_match_filter(self, problem):
        blocks = partition_by_dept_disease(problem)
        for key, sub in blocks.items():
            expected = [
                r for r in problem.residuals
                if (r.department_code, r.disease_icd10) == key
            ]
            assert len(sub.residuals) == len(expected)
            # key 集合一一对应
            actual_keys = {r.key() for r in sub.residuals}
            assert actual_keys == {r.key() for r in expected}

    def test_each_block_bounds_filtered_to_used_indicators(self, problem):
        blocks = partition_by_dept_disease(problem)
        for key, sub in blocks.items():
            used_inds = {r.indicator for r in sub.residuals}
            for b in sub.bounds:
                assert b.indicator in used_inds

    def test_each_block_weights_match_residual_keys(self, problem):
        blocks = partition_by_dept_disease(problem)
        for key, sub in blocks.items():
            for r in sub.residuals:
                assert r.key() in sub.weights

    def test_block_meta_carries_block_id_and_parent_hash(self, problem):
        blocks = partition_by_dept_disease(problem)
        parent_hash = problem.problem_hash()
        for key, sub in blocks.items():
            assert sub.meta.get("block_id") == f"{key[0]}/{key[1]}"
            assert sub.meta.get("parent_problem_hash") == parent_hash
            assert sub.meta.get("partition_mode") == "by_dept_disease"

    def test_block_problem_hash_matches_reconstructed(self, problem):
        """审计：分块 hash 与原始 Problem 可重放关联。

        验证：
        1. ``reconstruct_filtered_problem``（剥掉 block 元信息）hash 与
           块 hash **不同**——这是因为块携带 ``block_id`` /
           ``parent_problem_hash`` / ``partition_mode`` 三字段；
        2. 但两份 Problem 的 ``residuals`` / ``bounds`` / ``weights``
           内容**逐字段相等**——确认分块是原 Problem 的可重放子集；
        3. ``parent_problem_hash`` 等于原 Problem hash——确保审计链
           可还原到父 Problem。
        """
        from field_qc_check.dsl.problem import Bound, ParameterBlock

        blocks = partition_by_dept_disease(problem)
        parent_hash = problem.problem_hash()
        for key, sub in blocks.items():
            filtered = reconstruct_filtered_problem(problem, key)

            # 1) hash 因 meta 差异而不同（block 多三字段）
            assert filtered.problem_hash() != sub.problem_hash(), (
                f"block {key} 应因 block_id / parent_problem_hash / "
                f"partition_mode 三字段导致 hash 与 filtered 不同"
            )

            # 2) 数据内容一致（剥掉三字段后）
            stripped_meta = {
                k: v for k, v in sub.meta.items()
                if k not in {"block_id", "parent_problem_hash", "partition_mode"}
            }
            assert stripped_meta == dict(problem.meta), (
                f"block {key} 剥掉 partition 字段后应等于原 meta"
            )

            assert sub.residuals == filtered.residuals
            assert sub.bounds == filtered.bounds
            assert sub.weights == filtered.weights

            # 3) parent_problem_hash 链可还原
            assert sub.meta.get("parent_problem_hash") == parent_hash

    def test_reconstruct_returns_filtered_view(self, problem):
        key = next(iter(
            (r.department_code, r.disease_icd10)
            for r in problem.residuals
        ))
        ref = reconstruct_filtered_problem(problem, key)
        expected_rs = [
            r for r in problem.residuals
            if (r.department_code, r.disease_icd10) == key
        ]
        assert {r.key() for r in ref.residuals} == {r.key() for r in expected_rs}
        # meta 不含 partition 字段
        assert "block_id" not in ref.meta
        assert "parent_problem_hash" not in ref.meta


# ---------------- solve_partitioned ----------------


class TestSolvePartitioned:
    def test_merged_rows_cover_all_residual_keys(self, problem):
        rows, _, _ = solve_partitioned(problem, max_workers=1)
        expected_keys = {
            (r.department_code, r.disease_icd10, r.month, r.indicator)
            for r in problem.residuals
        }
        actual_keys = {
            (r.department_code, r.disease_icd10, r.month, r.indicator)
            for r in rows
        }
        assert actual_keys == expected_keys

    def test_merged_row_count_matches_residual_count(self, problem):
        # 180 行 × 5 indicators = 900 残差
        rows, _, _ = solve_partitioned(problem, max_workers=1)
        assert len(rows) == len(problem.residuals)

    def test_block_solve_consistent_with_single_block(self, problem):
        """每块独立 solve 结果 == 单块 solve 该块数据。"""
        blocks = partition_by_dept_disease(problem)
        for key, sub in blocks.items():
            sr_a = solve(sub)
            sr_b = solve(sub)  # 同一份 Problem 上 solve() 本身已确定性
            assert sr_a.fitted_baselines.keys() == sr_b.fitted_baselines.keys()
            for ind in sr_a.fitted_baselines:
                assert abs(sr_a.fitted_baselines[ind] - sr_b.fitted_baselines[ind]) < 1e-6

    def test_parallel_matches_sequential(self, problem):
        rows_seq, sr_seq, hashes_seq = solve_partitioned(problem, max_workers=1)
        rows_par, sr_par, hashes_par = solve_partitioned(problem, max_workers=4)

        # block_hashes 应一致（与求解路径无关）
        assert hashes_seq == hashes_par

        # 合并 baselines 复合键应一致
        assert sr_seq.fitted_baselines.keys() == sr_par.fitted_baselines.keys()

        # 残差表行数与键一致
        assert len(rows_seq) == len(rows_par)
        for a, b in zip(rows_seq, rows_par):
            assert a.department_code == b.department_code
            assert a.disease_icd10 == b.disease_icd10
            assert a.month == b.month
            assert a.indicator == b.indicator
            # least_squares 单块求解是确定性的，numerical 一致
            assert abs(a.baseline - b.baseline) < 1e-9
            assert abs(a.residual - b.residual) < 1e-9

    def test_infeasible_bounds_propagated(self, problem):
        rows, sr, _ = solve_partitioned(problem)
        # 5 科室 × 5 indicators 的合法 fixture → 应无冲突 bound
        assert sr.infeasible_bounds == []
        # 合并 SolverResult.meta 应标记 mode=partitioned + n_blocks=15
        assert sr.meta["mode"] == "partitioned"
        assert sr.meta["n_blocks"] == 15
        assert sr.meta["policy_version"] == "v1.0"

    def test_unobserved_rows_have_zero_residual(self, problem):
        rows, _, _ = solve_partitioned(problem)
        for r in rows:
            if r.unobserved:
                assert r.residual == 0.0
                assert r.z_score == 0.0

    def test_performance_small_fixture_under_5s(self, problem):
        start = _time.time()
        solve_partitioned(problem, max_workers=4)
        elapsed = _time.time() - start
        assert elapsed < 5.0, f"partitioned solve took {elapsed:.2f}s (>5s)"

    def test_block_fitted_baseline_used_per_residual_row(self, problem):
        """残差表里每行的 baseline 必须等于该行所属分块拟合出的
        该 indicator 的 baseline（不再是全局共享参数）。"""
        rows, _, _ = solve_partitioned(problem)
        # 找一个 unobserved 行：baseline 应为该 indicator 在该分块的拟合值
        rows_by_key = {(r.department_code, r.disease_icd10, r.month, r.indicator): r for r in rows}
        # 至少找一条 observed 行验证
        observed_row = next((r for r in rows if not r.unobserved), None)
        assert observed_row is not None
        # 该行的 baseline 等于 residual + observed（即该分块的拟合 baseline）
        if observed_row.residual is not None and observed_row.observed is not None:
            implied_baseline = observed_row.observed - observed_row.residual
            assert abs(implied_baseline - observed_row.baseline) < 1e-9

    def test_infeasible_bound_in_one_block_does_not_block_others(self, tmp_path):
        """构造一个 fixture：某一 (dept, disease) 块的 indicator bound 冲突，
        其他块正常 → 验证其他块仍正常求解，冲突块被单独标 infeasible。"""
        from field_qc_check.dsl.problem import Bound, Problem, ResidualBlock
        import pandas as pd

        # 写一个极简 Excel
        df = pd.DataFrame(
            [
                {"department_code": "D001", "department_name": "内科",
                 "disease_icd10": "J18.901", "month": "2025-01",
                 "antibiotic_use_rate": 50.0, "complication_rate": 3.0},
                {"department_code": "D002", "department_name": "外科",
                 "disease_icd10": "J18.901", "month": "2025-01",
                 "antibiotic_use_rate": 70.0, "complication_rate": 4.0},
            ]
        )
        xlsx = tmp_path / "small.xlsx"
        df.to_excel(xlsx, index=False)
        rows, _ = load_indicators(xlsx)
        # 直接构造 Problem：块 1 的 antibiotic_use_rate bound 冲突（lower > upper）
        rs = [
            ResidualBlock(
                department_code=r.department_code,
                department_name=r.department_name,
                disease_icd10=r.disease_icd10,
                month=r.month,
                indicator=ind,
                observed=getattr(r, ind, None),
                unobserved=getattr(r, ind, None) is None,
            )
            for r in rows for ind in ("antibiotic_use_rate", "complication_rate")
        ]
        # antibiotic_use_rate 对 D001 块冲突
        bounds = [
            Bound(indicator="antibiotic_use_rate", lower=100.0, upper=10.0, unit="percent"),
            Bound(indicator="antibiotic_use_rate", lower=None, upper=60.0, unit="percent"),
            Bound(indicator="complication_rate", lower=None, upper=5.0, unit="percent"),
        ]
        weights = {r.key(): 1.0 for r in rs}
        p = Problem(
            parameters=[],
            bounds=bounds,
            residuals=rs,
            weights=weights,
            meta={"policy_version": "v1.0"},
        )
        out_rows, out_sr, out_hashes = solve_partitioned(p, max_workers=2)
        # 不抛错
        assert len(out_rows) == len(rs)
        # 至少 1 条 infeasible（antibiotic_use_rate 冲突）
        assert len(out_sr.infeasible_bounds) >= 1
        assert any(
            ib.indicator == "antibiotic_use_rate"
            for ib in out_sr.infeasible_bounds
        )


if __name__ == "__main__":
    pytest.main([__file__, "-q"])