"""求解器测试：fit (least_squares 封装) + residual (残差表生成) + 对照测试。"""

from __future__ import annotations

import time
from pathlib import Path
from statistics import median

import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import load_indicators, load_policy
from field_qc_check.dsl.problem import (
    Bound,
    Problem,
    ResidualBlock,
    ResidualKey,
    ParameterBlock,
)
from field_qc_check.solver.fit import (
    InfeasibleBound,
    SolverResult,
    solve,
    _validate_bounds,
)
from field_qc_check.solver.residual import (
    ResidualRow,
    build_residual_table,
)


FIXTURES = Path(__file__).parent / "fixtures"
INDICATORS_XLSX = FIXTURES / "indicators.xlsx"
POLICY_JSON = FIXTURES / "policy.json"


# ---------------- helpers ----------------


def _load_problem() -> Problem:
    """复用 fixture：180 行脱敏样例 → ProblemSpec → Problem。"""
    rows, _ = load_indicators(INDICATORS_XLSX)
    policy = load_policy(POLICY_JSON)
    spec = _build_spec_from_indicators(rows, policy)
    return build_factory_dispatch(spec)


def _build_spec_from_indicators(rows, policy):
    """简单封装 loaders.build_problem 但跳过 pydantic → 走 dsl.expand。"""
    from field_qc_check.dsl.loaders import build_problem as loader_build_problem

    return loader_build_problem(rows, policy, baseline_window=6)


def _build_problem_from_residuals(residuals, bounds, weights=None, meta=None):
    """手工构造 Problem（用于边界用例）。"""
    return Problem(
        parameters=[
            ParameterBlock(
                indicator=r.indicator,
                baseline=r.baseline,
                weight=weights.get(r.key(), 1.0) if weights else 1.0,
            )
            for r in residuals
        ],
        bounds=bounds,
        residuals=residuals,
        weights=weights or {r.key(): 1.0 for r in residuals if not r.unobserved},
        meta=meta or {},
    )


# ---------------- fit.solve tests ----------------


class TestValidateBounds:
    def test_valid_bounds_pass_through(self):
        bounds = [
            Bound(indicator="x", lower=0.0, upper=100.0, unit="percent"),
            Bound(indicator="y", lower=None, upper=10.0, unit="count"),
        ]
        valid, infeasible = _validate_bounds(bounds)
        assert len(valid) == 2
        assert infeasible == []

    def test_lower_greater_than_upper_marked_infeasible(self):
        bounds = [
            Bound(indicator="x", lower=50.0, upper=10.0, unit="percent"),
            Bound(indicator="y", lower=0.0, upper=100.0, unit="percent"),
        ]
        valid, infeasible = _validate_bounds(bounds)
        assert len(valid) == 1
        assert valid[0].indicator == "y"
        assert len(infeasible) == 1
        assert infeasible[0].indicator == "x"
        assert infeasible[0].reason == "lower > upper"

    def test_no_bounds_no_infeasible(self):
        bounds = [Bound(indicator="x", lower=None, upper=None, unit="count")]
        valid, infeasible = _validate_bounds(bounds)
        assert len(valid) == 1
        assert infeasible == []


class TestSolve:
    def test_happy_path_180_rows_under_5_seconds(self):
        problem = _load_problem()
        t0 = time.perf_counter()
        result = solve(problem)
        elapsed = time.perf_counter() - t0
        assert elapsed < 5.0, f"求解耗时 {elapsed:.2f}s 超过 5 秒预算"
        assert isinstance(result, SolverResult)
        assert result.status >= 0
        assert result.cost >= 0.0
        assert len(result.fitted_baselines) > 0
        assert len(result.fitted_per_block) == len(problem.residuals)
        assert result.meta["n_residuals"] == len(problem.residuals)

    def test_fitted_baseline_within_policy_bounds(self):
        """fitted baseline 必须满足 policy bound（除非 infeasible）。"""
        problem = _load_problem()
        result = solve(problem)
        bounds_by_ind = {b.indicator: b for b in problem.bounds}
        for ind, val in result.fitted_baselines.items():
            b = bounds_by_ind.get(ind)
            if b is None:
                continue
            if b.lower is not None:
                assert val >= b.lower - 1e-6, f"{ind}={val} < bound lower {b.lower}"
            if b.upper is not None:
                assert val <= b.upper + 1e-6, f"{ind}={val} > bound upper {b.upper}"

    def test_unobserved_rows_participate_with_zero_weight(self):
        """unobserved 行（weight=0）参与但残差=0；最终 baseline 与剔除 unobserved 的结果应等价。"""
        problem = _load_problem()
        result_with_unobs = solve(problem)

        # 构造一份剔除 unobserved 的副本
        observed_residuals = [r for r in problem.residuals if not r.unobserved]
        trimmed = Problem(
            parameters=[ParameterBlock(indicator=r.indicator, baseline=r.baseline) for r in observed_residuals],
            bounds=list(problem.bounds),
            residuals=observed_residuals,
            weights={r.key(): 1.0 for r in observed_residuals},
            meta=dict(problem.meta),
        )
        result_trimmed = solve(trimmed)

        # 同一 indicator 的 fitted baseline 应当几乎一致
        for ind, val in result_with_unobs.fitted_baselines.items():
            if ind in result_trimmed.fitted_baselines:
                assert abs(val - result_trimmed.fitted_baselines[ind]) < 1e-6

    def test_infeasible_bound_listed_not_raised(self):
        """冲突 bound（lower > upper）单独列出，不抛错。"""
        # 构造一个 conflict bound
        conflict = Bound(indicator="antibiotic_use_rate", lower=80.0, upper=10.0, unit="percent")
        problem = _load_problem()
        problem_with_conflict = Problem(
            parameters=list(problem.parameters),
            bounds=list(problem.bounds) + [conflict],
            residuals=list(problem.residuals),
            weights=dict(problem.weights),
            meta=dict(problem.meta),
        )
        result = solve(problem_with_conflict)
        assert any(b.indicator == "antibiotic_use_rate" for b in result.infeasible_bounds)
        # conflict 不应使求解失败
        assert result.status >= 0

    def test_infeasible_bound_excluded_from_x0_bounds(self):
        """infeasible bound 不参与 x 的上下界计算 → 拟合 baseline 不受其影响。"""
        conflict = Bound(indicator="antibiotic_use_rate", lower=80.0, upper=10.0, unit="percent")
        problem = _load_problem()

        result_clean = solve(problem)
        problem_with_conflict = Problem(
            parameters=list(problem.parameters),
            bounds=list(problem.bounds) + [conflict],
            residuals=list(problem.residuals),
            weights=dict(problem.weights),
            meta=dict(problem.meta),
        )
        result_conflict = solve(problem_with_conflict)
        # antibiotic_use_rate 的 baseline 应该一样
        assert abs(
            result_clean.fitted_baselines.get("antibiotic_use_rate", 0.0)
            - result_conflict.fitted_baselines.get("antibiotic_use_rate", 0.0)
        ) < 1e-6

    def test_empty_problem_returns_empty_result(self):
        empty = Problem()
        result = solve(empty)
        assert result.fitted_baselines == {}
        assert result.fitted_per_block == {}
        assert result.status == 0

    def test_weights_override(self):
        """weights 覆盖 → fitted baseline 偏向高权重观测。"""
        problem = _load_problem()

        # 默认权重：observed=1.0, unobserved=0.1
        result_default = solve(problem)

        # 加权偏向 D001/D002（前半科室）：把这两个科室的权重放大 10 倍
        heavy_weights = dict(problem.weights)
        for r in problem.residuals:
            if r.department_code in ("D001", "D002"):
                heavy_weights[r.key()] = 10.0
        result_heavy = solve(problem, weights=heavy_weights)

        # 至少有一个 indicator 的 fitted baseline 偏向 D001/D002（即与 default 不同）
        differs = any(
            abs(result_heavy.fitted_baselines.get(ind, 0.0) - result_default.fitted_baselines.get(ind, 0.0)) > 1e-3
            for ind in result_default.fitted_baselines
        )
        assert differs, "weighted override should shift baseline"


# ---------------- build_residual_table tests ----------------


class TestBuildResidualTable:
    def test_returns_row_per_residual(self):
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem, run_id="test-run-001")
        assert len(rows) == len(problem.residuals)
        assert all(isinstance(r, ResidualRow) for r in rows)

    def test_residual_equals_observed_minus_baseline(self):
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem)
        for r, row in zip(problem.residuals, rows):
            if r.unobserved or r.observed is None:
                assert row.residual == 0.0
                continue
            if row.baseline is None:
                continue
            expected = float(r.observed) - float(row.baseline)
            assert abs(row.residual - expected) < 1e-6, (
                f"residual mismatch for {r.key()}: "
                f"got {row.residual}, expected {expected}"
            )

    def test_z_score_present_for_observed(self):
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem)
        observed_rows = [r for r in rows if not r.unobserved and r.observed is not None]
        assert len(observed_rows) > 0
        assert all(r.z_score is not None for r in observed_rows)

    def test_bound_violation_flagged(self):
        """已知 fixture：D002/E11.9/2025-06 antibiotic_use_rate=72.5 越线 60。"""
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem)
        # 找到 D002/E11.9/2025-06/antibiotic_use_rate
        target = [
            r for r in rows
            if r.department_code == "D002"
            and r.disease_icd10 == "E11.9"
            and r.month == "2025-06"
            and r.indicator == "antibiotic_use_rate"
        ]
        assert len(target) == 1
        assert target[0].bound_violated is True

    def test_run_id_propagated(self):
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem, run_id="abc-123")
        assert all(r.run_id == "abc-123" for r in rows)

    def test_unobserved_row_has_zero_residual_and_zero_z(self):
        """手工构造含 unobserved 的 Problem：unobserved 行残差=z=0。"""
        problem = _load_problem()

        # 注入 2 个 unobserved 行
        from field_qc_check.dsl.problem import ResidualBlock as RB
        unobs1 = RB(
            department_code="D001", department_name="内科", disease_icd10="E11.9",
            month="2025-01", indicator="complication_rate", observed=None,
            baseline=5.0, residual=None, z_score=None, priority=None,
            bound_violated=False, unobserved=True,
            policy_version="v1.0", source="test",
        )
        unobs2 = RB(
            department_code="D002", department_name="外科", disease_icd10="J18.901",
            month="2025-02", indicator="mortality", observed=None,
            baseline=1.0, residual=None, z_score=None, priority=None,
            bound_violated=False, unobserved=True,
            policy_version="v1.0", source="test",
        )
        problem_with_unobs = Problem(
            parameters=list(problem.parameters),
            bounds=list(problem.bounds),
            residuals=list(problem.residuals) + [unobs1, unobs2],
            weights={**problem.weights, unobs1.key(): 0.1, unobs2.key(): 0.1},
            meta=dict(problem.meta),
        )

        result = solve(problem_with_unobs)
        rows = build_residual_table(result, problem_with_unobs)
        unobs_rows = [r for r in rows if r.unobserved]
        assert len(unobs_rows) == 2
        assert all(r.residual == 0.0 for r in unobs_rows)
        assert all(r.z_score == 0.0 for r in unobs_rows)


# ---------------- 对照测试：naive baseline vs least_squares ----------------


def _naive_baselines_and_residuals(problem: Problem) -> list[ResidualBlock]:
    """基础对照实现：按 indicator 取所有 observed 中位数 → 残差。

    与 ``least_squares`` 同一颗粒度（每 indicator 一个 baseline），便于
    对比 top-N 重合度。
    """
    # 1. 按 indicator 分组 observed
    groups: dict[str, list[float]] = {}
    for r in problem.residuals:
        if r.unobserved or r.observed is None:
            continue
        groups.setdefault(r.indicator, []).append(float(r.observed))

    # 2. 每组中位数
    baselines = {k: median(v) for k, v in groups.items()}

    # 3. 写回 residual
    out: list[ResidualBlock] = []
    for r in problem.residuals:
        baseline = baselines.get(r.indicator)
        if r.unobserved or r.observed is None or baseline is None:
            new_r = ResidualBlock(**{**r.__dict__, "residual": 0.0})
        else:
            new_r = ResidualBlock(**{**r.__dict__, "residual": float(r.observed) - baseline})
        out.append(new_r)
    return out


def _top_n_by_abs_residual(residuals: list[ResidualBlock], n: int = 10) -> set[ResidualKey]:
    return set(
        r.key()
        for r in sorted(residuals, key=lambda x: abs(x.residual or 0.0), reverse=True)[:n]
    )


def _top_n_from_residual_rows(rows: list, n: int = 10) -> set[ResidualKey]:
    return set(
        (
            r.department_code,
            r.disease_icd10,
            r.month,
            r.indicator,
        )
        for r in sorted(rows, key=lambda x: abs(x.residual or 0.0), reverse=True)[:n]
    )


class TestCompareToNaiveBaseline:
    def test_top10_overlap_at_least_80_percent_180_rows(self):
        """180 行 fixture：least_squares top-10 与 naive top-10 重合度 ≥ 80%。"""
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem)

        naive_residuals = _naive_baselines_and_residuals(problem)

        top10_lsq = _top_n_from_residual_rows(rows, n=10)
        top10_naive = _top_n_by_abs_residual(naive_residuals, n=10)

        overlap = len(top10_lsq & top10_naive)
        ratio = overlap / 10.0
        assert ratio >= 0.8, (
            f"top-10 重合度 {ratio:.0%} < 80%；"
            f"least_squares: {top10_lsq} | naive: {top10_naive}"
        )

    def test_top5_overlap_at_least_60_percent(self):
        """top-5 ≥ 60% 重合（更严格的前列名次一致性）。"""
        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem)

        naive_residuals = _naive_baselines_and_residuals(problem)

        top5_lsq = _top_n_from_residual_rows(rows, n=5)
        top5_naive = _top_n_by_abs_residual(naive_residuals, n=5)

        overlap = len(top5_lsq & top5_naive)
        ratio = overlap / 5.0
        assert ratio >= 0.6, f"top-5 重合度 {ratio:.0%} < 60%"

    def test_least_squares_tighter_than_naive_on_cost(self):
        """least_squares 拟合 cost 应当不高于 naive 中位数方案（同颗粒度）。"""
        problem = _load_problem()
        result = solve(problem)

        # naive cost = sum((observed - median_per_indicator)^2) for observed
        naive_cost = 0.0
        groups: dict[str, list[float]] = {}
        for r in problem.residuals:
            if r.unobserved or r.observed is None:
                continue
            groups.setdefault(r.indicator, []).append(float(r.observed))
        for vals in groups.values():
            med = median(vals)
            naive_cost += sum((v - med) ** 2 for v in vals)

        # least_squares 解出的 cost 应该 ≤ naive cost（因为 least_squares 最小化）
        assert result.cost <= naive_cost + 1e-3, (
            f"least_squares cost {result.cost} > naive {naive_cost}"
        )


# ---------------- 性能与边界集成 ----------------


class TestSolverIntegration:
    def test_full_pipeline_csv_writable(self, tmp_path):
        """端到端：load → solve → residual → CSV。"""
        import csv

        problem = _load_problem()
        result = solve(problem)
        rows = build_residual_table(result, problem, run_id="e2e-test")

        out_path = tmp_path / "residuals.csv"
        with out_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "run_id", "department_code", "department_name", "disease_icd10",
                    "month", "indicator", "observed", "baseline", "residual",
                    "z_score", "bound_violated", "unobserved", "policy_version", "source",
                ]
            )
            for r in rows:
                writer.writerow(
                    [
                        r.run_id, r.department_code, r.department_name, r.disease_icd10,
                        r.month, r.indicator, r.observed, r.baseline, r.residual,
                        r.z_score, r.bound_violated, r.unobserved, r.policy_version, r.source,
                    ]
                )

        assert out_path.exists()
        assert out_path.stat().st_size > 1000

    def test_summary_meta_populated(self):
        problem = _load_problem()
        result = solve(problem)
        assert "n_residuals" in result.meta
        assert "n_observed" in result.meta
        assert "n_unobserved" in result.meta
        assert "n_params" in result.meta
        assert "n_valid_bounds" in result.meta
        assert "n_infeasible_bounds" in result.meta
        assert result.meta["n_residuals"] == len(problem.residuals)
        assert result.meta["n_observed"] + result.meta["n_unobserved"] == len(problem.residuals)
