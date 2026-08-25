"""对照测试套件：基础 baseline 实现（``_naive`` 中位数） vs ``least_squares``。

**目的**（spec §4 核心差异化 (b)）：

- 验证 ``least_squares`` 拟合结果与一个**最朴素**的中位数方案排序前 10 高
  重合（≥ 80%），证明拟合路径**没有把明显异常点错误地拉回**；
- 输出可复现的对照报告（top-10 重合度 + cost 比例），便于跨 round 趋势
  比较。

**对比维度**：

1. ``top-10`` / ``top-20`` 残差排序重合度（按 ``|residual|`` 排序）
2. ``cost`` 比例（least_squares 应当更小或持平）
3. 边界情形（unobserved 行、conflict bound）
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import build_problem, load_indicators, load_policy
from field_qc_check.dsl.problem import Problem
from field_qc_check.solver._naive import (
    naive_residuals,
    naive_solve,
    top_n_keys,
    top_n_overlap_ratio,
)
from field_qc_check.solver.fit import solve
from field_qc_check.solver.priority import HIGH, MED, LOW, rank_many
from field_qc_check.solver.residual import ResidualRow, build_residual_table


FIXTURES = Path(__file__).parent / "fixtures"
INDICATORS_180_XLSX = FIXTURES / "indicators.xlsx"  # 180 行（5 科 × 3 病 × 12 月）
INDICATORS_1K_XLSX = FIXTURES / "indicators_1k.xlsx"  # 1000 行（5 科 × 5 病 × 40 月）
POLICY_JSON = FIXTURES / "policy.json"

# 报告输出位置：tests/logs/compare_report.json（不入仓）
REPORT_PATH = Path(__file__).parent / "logs" / "compare_report.json"


# ---------------- helpers ----------------


def _load_problem_from_xlsx(xlsx_path: Path) -> Problem:
    """复用 fixture → Problem。"""

    rows, _ = load_indicators(xlsx_path)
    policy = load_policy(POLICY_JSON)
    spec = build_problem(rows, policy, baseline_window=6)
    return build_factory_dispatch(spec)


def _top_n_from_residual_rows(rows: list[ResidualRow], n: int) -> list:
    """从 ``ResidualRow`` 列表按 ``|residual|`` 倒序取前 N 个 ``ResidualKey``。"""

    def _sort_key(r: ResidualRow):
        res = abs(r.residual or 0.0)
        return (-res, (r.department_code, r.disease_icd10, r.month, r.indicator))

    return [
        (r.department_code, r.disease_icd10, r.month, r.indicator)
        for r in sorted(rows, key=_sort_key)[:n]
    ]


def _both_residuals(
    problem: Problem,
) -> tuple[list[ResidualRow], list]:
    """同时跑 ``least_squares`` 和 ``naive``，返回 (lsq_rows, naive_residuals)。"""

    # least_squares
    lsq_result = solve(problem)
    lsq_rows = build_residual_table(lsq_result, problem)

    # naive
    naive = naive_residuals(problem)

    return lsq_rows, naive


def _build_compare_record(
    label: str,
    n_residuals: int,
    overlap_10: float,
    overlap_20: Optional[float],
    lsq_cost: float,
    naive_cost: float,
    elapsed_lsq: float,
    elapsed_naive: float,
) -> dict:
    """一条对照记录（供 reports 写入）。"""

    cost_ratio = (lsq_cost / naive_cost) if naive_cost > 1e-9 else None
    return {
        "fixture": label,
        "n_residuals": n_residuals,
        "top_10_overlap": round(overlap_10, 4),
        "top_20_overlap": round(overlap_20, 4) if overlap_20 is not None else None,
        "lsq_cost": round(lsq_cost, 4),
        "naive_cost": round(naive_cost, 4),
        "cost_ratio_lsq_over_naive": round(cost_ratio, 4) if cost_ratio is not None else None,
        "elapsed_lsq_sec": round(elapsed_lsq, 4),
        "elapsed_naive_sec": round(elapsed_naive, 4),
    }


# ---------------- 180 行 fixture 对照 ----------------


class TestCompare180Rows:
    """180 行（5 科 × 3 病 × 12 月）脱敏样例对照。"""

    def test_top_10_overlap_at_least_80_percent(self):
        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        top10_lsq = _top_n_from_residual_rows(lsq_rows, n=10)
        top10_naive = top_n_keys(naive, n=10)

        overlap = top_n_overlap_ratio(top10_lsq, top10_naive, n=10)
        assert overlap >= 0.8, (
            f"top-10 重合度 {overlap:.0%} < 80%；"
            f"lsq={top10_lsq[:10]} | naive={top10_naive[:10]}"
        )

    def test_top_20_overlap_at_least_70_percent(self):
        """top-20 ≥ 70% 重合（更宽松的中段一致性）。"""

        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        top20_lsq = _top_n_from_residual_rows(lsq_rows, n=20)
        top20_naive = top_n_keys(naive, n=20)

        overlap = top_n_overlap_ratio(top20_lsq, top20_naive, n=20)
        assert overlap >= 0.7, f"top-20 重合度 {overlap:.0%} < 70%"

    def test_least_squares_cost_leq_naive(self):
        """least_squares 拟合 cost 应当 ≤ naive（中位数） cost。"""

        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        # lsq cost = sum(weight^2 * (observed - x_fit)^2)
        lsq_result = solve(problem)
        lsq_cost = float(lsq_result.cost)

        # naive cost = sum(weight^2 * (observed - median)^2)
        naive_solver_result = naive_solve(problem)
        naive_cost = float(naive_solver_result.cost)

        assert lsq_cost <= naive_cost + 1e-3, (
            f"lsq cost {lsq_cost:.4f} > naive cost {naive_cost:.4f}"
        )

    def test_top_5_overlap_at_least_60_percent(self):
        """top-5 ≥ 60% 重合（更严格的前列名次一致性）。"""

        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        top5_lsq = _top_n_from_residual_rows(lsq_rows, n=5)
        top5_naive = top_n_keys(naive, n=5)

        overlap = top_n_overlap_ratio(top5_lsq, top5_naive, n=5)
        assert overlap >= 0.6, f"top-5 重合度 {overlap:.0%} < 60%"


# ---------------- 1000 行 fixture 对照 ----------------


class TestCompare1000Rows:
    """1000 行（5 科 × 5 病 × 40 月）规模对照。"""

    def test_top_10_overlap_at_least_80_percent_1k(self):
        problem = _load_problem_from_xlsx(INDICATORS_1K_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        top10_lsq = _top_n_from_residual_rows(lsq_rows, n=10)
        top10_naive = top_n_keys(naive, n=10)

        overlap = top_n_overlap_ratio(top10_lsq, top10_naive, n=10)
        assert overlap >= 0.8, (
            f"1k fixture: top-10 重合度 {overlap:.0%} < 80%"
        )

    def test_top_20_overlap_at_least_70_percent_1k(self):
        problem = _load_problem_from_xlsx(INDICATORS_1K_XLSX)
        lsq_rows, naive = _both_residuals(problem)

        top20_lsq = _top_n_from_residual_rows(lsq_rows, n=20)
        top20_naive = top_n_keys(naive, n=20)

        overlap = top_n_overlap_ratio(top20_lsq, top20_naive, n=20)
        assert overlap >= 0.7, f"1k fixture: top-20 重合度 {overlap:.0%} < 70%"

    def test_least_squares_cost_leq_naive_1k(self):
        problem = _load_problem_from_xlsx(INDICATORS_1K_XLSX)
        lsq_result = solve(problem)
        naive_result = naive_solve(problem)
        assert lsq_result.cost <= naive_result.cost + 1e-3


# ---------------- 行为契约 ----------------


class TestNaiveBaselineContract:
    """``_naive`` 模块行为契约（与 ``least_squares`` 解耦）。"""

    def test_naive_baselines_indicator_keys_complete(self):
        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        from field_qc_check.solver._naive import naive_baselines

        baselines = naive_baselines(problem)
        # 至少覆盖所有出现过的 indicator
        for r in problem.residuals:
            assert r.indicator in baselines

    def test_naive_residuals_returns_same_length(self):
        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        naive = naive_residuals(problem)
        assert len(naive) == len(problem.residuals)

    def test_naive_residuals_unobserved_zero(self):
        """unobserved 行 → residual=0（不污染排序）。"""

        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        naive = naive_residuals(problem)
        for orig, new in zip(problem.residuals, naive):
            if orig.unobserved or orig.observed is None:
                assert new.residual == 0.0

    def test_naive_solve_solver_meta_tagged(self):
        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        result = naive_solve(problem)
        assert result.meta.get("solver") == "naive_median"
        assert result.meta.get("n_residuals") == len(problem.residuals)

    def test_naive_solver_cost_matches_naive_residuals_sum(self):
        """``naive_solve.cost`` 应等于 ``naive_residuals`` 残差平方加权和。"""

        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        naive = naive_residuals(problem)
        solver_result = naive_solve(problem)

        manual_cost = 0.0
        for r in naive:
            if r.unobserved or r.observed is None:
                continue
            weight = float(problem.weights.get(r.key(), 1.0))
            diff = float(r.residual or 0.0)
            manual_cost += (weight * diff) ** 2

        assert abs(solver_result.cost - manual_cost) < 1e-6

    def test_top_n_keys_handles_n_larger_than_length(self):
        problem = _load_problem_from_xlsx(INDICATORS_180_XLSX)
        naive = naive_residuals(problem)
        # n > len(residuals) → 返回全部
        keys = top_n_keys(naive, n=len(naive) + 100)
        assert len(keys) == len(naive)

    def test_top_n_overlap_ratio_empty_inputs(self):
        assert top_n_overlap_ratio([], [], n=10) == 0.0
        assert top_n_overlap_ratio([], [], n=0) == 0.0


# ---------------- 对照报告落盘 ----------------


class TestCompareReport:
    """对照报告写入 ``tests/logs/compare_report.json``，供跨 round 趋势比较。"""

    def test_write_compare_report(self):
        report_records: list[dict] = []

        for label, xlsx in [
            ("indicators_180", INDICATORS_180_XLSX),
            ("indicators_1k", INDICATORS_1K_XLSX),
        ]:
            problem = _load_problem_from_xlsx(xlsx)
            n = len(problem.residuals)

            t0 = time.perf_counter()
            lsq_result = solve(problem)
            elapsed_lsq = time.perf_counter() - t0
            lsq_rows = build_residual_table(lsq_result, problem)

            t0 = time.perf_counter()
            naive = naive_residuals(problem)
            naive_result = naive_solve(problem)
            elapsed_naive = time.perf_counter() - t0

            top10_lsq = _top_n_from_residual_rows(lsq_rows, n=10)
            top10_naive = top_n_keys(naive, n=10)
            top20_lsq = _top_n_from_residual_rows(lsq_rows, n=20)
            top20_naive = top_n_keys(naive, n=20)

            overlap_10 = top_n_overlap_ratio(top10_lsq, top10_naive, n=10)
            overlap_20 = top_n_overlap_ratio(top20_lsq, top20_naive, n=20)

            report_records.append(
                _build_compare_record(
                    label=label,
                    n_residuals=n,
                    overlap_10=overlap_10,
                    overlap_20=overlap_20,
                    lsq_cost=float(lsq_result.cost),
                    naive_cost=float(naive_result.cost),
                    elapsed_lsq=elapsed_lsq,
                    elapsed_naive=elapsed_naive,
                )
            )

        # 写入 logs/（不入仓；.gitignore 已排除）
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with REPORT_PATH.open("w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": "v1",
                    "records": report_records,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        assert REPORT_PATH.exists()
        assert REPORT_PATH.stat().st_size > 200
        # 至少 1k fixture 也在 records 里
        with REPORT_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        labels = [r["fixture"] for r in data["records"]]
        assert "indicators_180" in labels
        assert "indicators_1k" in labels
        # top_10_overlap 必须 ≥ 0.8（基线门槛）
        for r in data["records"]:
            assert r["top_10_overlap"] >= 0.8, (
                f"{r['fixture']}: top_10_overlap={r['top_10_overlap']} < 0.8"
            )


# ---------------- 优先级分布与 sanity ----------------


class TestCompareSanity:
    """两条路径在 priority 分布 + 异常行标记上的一致性。"""

    def test_high_priority_count_at_least_naive(self):
        """least_squares 的 high 优先级数应当 ≥ naive（中位数对 bound 不敏感，
        naive 也能识别 bound_violated；least_squares 多靠 z_score 升级）。"""

        problem = _load_problem_from_xlsx(INDICATORS_1K_XLSX)
        lsq_rows, _ = _both_residuals(problem)
        # lsq_rows 来自 build_residual_table，priority=None；这里手动 rank
        rank_many(lsq_rows)

        # 计算 naive 对应的 priority（用同一规则；无 z_score）
        from field_qc_check.solver.residual import ResidualRow

        naive = naive_residuals(problem)
        naive_rows = []
        bounds_by_ind: dict[str, list] = {}
        for b in problem.bounds:
            bounds_by_ind.setdefault(b.indicator, []).append(b)
        for r in naive:
            bound_violated = False
            if r.observed is not None:
                for bnd in bounds_by_ind.get(r.indicator, []):
                    if bnd.lower is not None and r.observed < bnd.lower:
                        bound_violated = True
                    if bnd.upper is not None and r.observed > bnd.upper:
                        bound_violated = True
            naive_rows.append(
                ResidualRow(
                    department_code=r.department_code,
                    department_name=r.department_name,
                    disease_icd10=r.disease_icd10,
                    month=r.month,
                    indicator=r.indicator,
                    observed=r.observed,
                    baseline=None,
                    residual=r.residual,
                    z_score=None,
                    bound_violated=bound_violated,
                    unobserved=r.unobserved,
                )
            )
        rank_many(naive_rows)

        lsq_high = sum(1 for r in lsq_rows if r.priority == HIGH)
        naive_high = sum(1 for r in naive_rows if r.priority == HIGH)

        # naive 没有 z_score，只能靠 bound_violated 升级 → high 数 ≤ least_squares
        assert lsq_high >= naive_high, (
            f"lsq high={lsq_high} < naive high={naive_high}"
        )

    def test_unobserved_priority_distribution_sane_1k(self):
        """1k fixture 含 unobserved 行：least_squares 下应被降档（绝大多数非 high）。"""

        problem = _load_problem_from_xlsx(INDICATORS_1K_XLSX)
        lsq_rows, _ = _both_residuals(problem)
        rank_many(lsq_rows)

        # 找 unobserved 行
        unobs = [r for r in lsq_rows if r.unobserved]
        assert len(unobs) > 0, "1k fixture 应至少包含 unobserved 行"

        # unobserved 不应是 high（除非 bound_violated；但 unobserved 通常 observed=None）
        # 这里只断言：unobserved 行不全是 high
        assert any(r.priority != HIGH for r in unobs), (
            f"unobserved 行全是 HIGH 是不合理的：{unobs[:5]}"
        )


# ---------------- 配置门 ----------------


if __name__ == "__main__":
    pytest.main([__file__, "-q"])