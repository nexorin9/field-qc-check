"""1000 行 + 5000 行性能 benchmark + 边界用例。

验证：
- 1000 行（5 科室 × 5 单病种 × 40 月）端到端求解 ≤ 5 秒
- 5000 行（5 科室 × 5 单病种 × 200 月）端到端求解 ≤ 30 秒（@-m slow 默认跳过）
- unobserved 行不抛错，权重为 0.1
- 冲突 bound 单独列入 infeasible，不影响主求解路径
- 残差表行数 = fixture 行数 × 指标数
- 求解耗时追加写入 tests/logs/bench.log（不入仓，.gitignore 已排除）
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import (
    OBSERVED_WEIGHT,
    UNOBSERVED_WEIGHT,
    build_problem,
    load_indicators,
    load_policy,
)
from field_qc_check.dsl.problem import Bound, Problem
from field_qc_check.solver.fit import solve
from field_qc_check.solver.priority import HIGH, MED, LOW, rank_many
from field_qc_check.solver.residual import build_residual_table


FIXTURES = Path(__file__).parent / "fixtures"
INDICATORS_1K_XLSX = FIXTURES / "indicators_1k.xlsx"
INDICATORS_5K_XLSX = FIXTURES / "indicators_5k.xlsx"
POLICY_JSON = FIXTURES / "policy.json"
BENCH_LOG = Path(__file__).parent / "logs" / "bench.log"

# 性能预算（秒）
BUDGET_1K_SEC = 5.0
BUDGET_5K_SEC = 30.0


# ---------------- helpers ----------------


def _append_bench_log(line: str) -> None:
    """追加一行到 tests/logs/bench.log；目录不存在则创建。"""

    BENCH_LOG.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with BENCH_LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{ts}\t{line}\n")


def _end_to_end(problem: Problem) -> tuple[float, list]:
    """端到端：solve → residual → priority；返回 (耗时秒, ResidualRow 列表)。"""

    t0 = time.perf_counter()
    solver_result = solve(problem)
    rows = build_residual_table(solver_result, problem)
    rank_many(rows)
    elapsed = time.perf_counter() - t0
    return elapsed, rows


def _build_problem_from_xlsx(xlsx_path: Path) -> Problem:
    """加载指标 Excel + policy.json → factory dispatch → Problem。"""

    rows, _ = load_indicators(xlsx_path)
    policy = load_policy(POLICY_JSON)
    spec = build_problem(rows, policy, baseline_window=6)
    return build_factory_dispatch(spec)


def _load_problem_with_conflict() -> Problem:
    """加载 1000 行 + 在末尾追加一条 conflict bound（lower > upper）。"""

    problem = _build_problem_from_xlsx(INDICATORS_1K_XLSX)
    conflict = Bound(
        indicator="antibiotic_use_rate", lower=80.0, upper=10.0, unit="percent"
    )
    return Problem(
        parameters=list(problem.parameters),
        bounds=list(problem.bounds) + [conflict],
        residuals=list(problem.residuals),
        weights=dict(problem.weights),
        meta=dict(problem.meta),
    )


# ---------------- 1000 行 benchmark ----------------


class TestBench1k:
    """1000 行（5 科室 × 5 单病种 × 40 月）性能 + 边界。"""

    def test_end_to_end_under_5_seconds(self):
        """1000 行脱敏样例端到端（solve + residual + priority）≤ 5 秒。"""

        problem = _build_problem_from_xlsx(INDICATORS_1K_XLSX)

        # 验证残差行数：1000 行 × 5 policy indicator = 5000 条残差
        assert len(problem.residuals) == 5000, (
            f"预期 5000 条残差，实际 {len(problem.residuals)}"
        )

        elapsed, residual_rows = _end_to_end(problem)
        assert len(residual_rows) == 5000

        # 性能断言：5 秒预算
        assert elapsed < BUDGET_1K_SEC, (
            f"端到端耗时 {elapsed:.2f}s 超过 {BUDGET_1K_SEC} 秒预算"
        )
        _append_bench_log(f"1k\trows=1000\tresiduals=5000\telapsed_sec={elapsed:.4f}")

    def test_unobserved_rows_handled_without_crash(self):
        """unobserved 行（≈5%）权重为 0.1，不抛错，且 baseline 收敛。"""

        rows, _ = load_indicators(INDICATORS_1K_XLSX)
        policy = load_policy(POLICY_JSON)
        spec = build_problem(rows, policy, baseline_window=6)
        problem = build_factory_dispatch(spec)

        # 检查 weights：缺字段块 → 0.1，正常块 → 1.0
        low_weight_keys = [
            k for k, v in problem.weights.items() if v <= UNOBSERVED_WEIGHT
        ]
        assert len(low_weight_keys) > 0, "fixture 应至少包含 unobserved 行"

        elapsed, residual_rows = _end_to_end(problem)
        assert elapsed < BUDGET_1K_SEC

        # unobserved 行的 ResidualRow 应标记 unobserved=True
        unobserved_residuals = [r for r in residual_rows if r.unobserved]
        assert len(unobserved_residuals) > 0

    def test_bound_conflict_listed_separately(self):
        """追加 conflict bound（lower > upper）→ 单独列入 infeasible，不影响主求解。"""

        problem = _load_problem_with_conflict()
        solver_result = solve(problem)

        assert any(
            b.indicator == "antibiotic_use_rate" for b in solver_result.infeasible_bounds
        ), "冲突 bound 应被列入 infeasible_bounds"

        # 主求解路径仍正常收敛
        assert solver_result.status >= 0
        assert len(solver_result.fitted_baselines) > 0

    def test_priority_distribution_has_high(self):
        """1k fixture 含 3% 越红线行 → high 优先级至少若干条。"""

        problem = _build_problem_from_xlsx(INDICATORS_1K_XLSX)

        elapsed, residual_rows = _end_to_end(problem)
        counts = {HIGH: 0, MED: 0, LOW: 0}
        for r in residual_rows:
            counts[r.priority or LOW] += 1

        # 至少要几条 high
        assert counts[HIGH] > 0, f"1k fixture 应至少产生 1 条 high 优先级；分布：{counts}"


# ---------------- 5000 行 benchmark（CI 默认跳过） ----------------


@pytest.mark.slow
class TestBench5k:
    """5000 行（5 科室 × 5 单病种 × 200 月）性能 benchmark。

    默认情况下 CI 跳过（`pytest -q` 不含 `-m slow`）；手动跑：
        pytest tests/test_bench.py -m slow -v
    """

    def test_end_to_end_under_30_seconds(self):
        """5000 行脱敏样例端到端（solve + residual + priority）≤ 30 秒。"""

        # 契约：fixture 形状（5 × 5 × 200 = 5000）
        df = pd.read_excel(INDICATORS_5K_XLSX)
        assert len(df) == 5000, f"5k fixture 应为 5000 行，实际 {len(df)}"
        assert df["department_code"].nunique() == 5
        assert df["disease_icd10"].nunique() == 5
        assert df["month"].nunique() == 200

        problem = _build_problem_from_xlsx(INDICATORS_5K_XLSX)

        # 残差行数：5000 行 × 5 policy indicator = 25000 条
        assert len(problem.residuals) == 25000, (
            f"预期 25000 条残差，实际 {len(problem.residuals)}"
        )

        elapsed, residual_rows = _end_to_end(problem)
        assert len(residual_rows) == 25000

        # 性能断言：30 秒预算
        assert elapsed < BUDGET_5K_SEC, (
            f"5000 行端到端耗时 {elapsed:.2f}s 超过 {BUDGET_5K_SEC} 秒预算"
        )
        _append_bench_log(f"5k\trows=5000\tresiduals=25000\telapsed_sec={elapsed:.4f}")

    def test_unobserved_rows_handled(self):
        """5k fixture 含 ~5% unobserved 行；权重 0.1，baseline 收敛，≤ 30 秒。"""

        problem = _build_problem_from_xlsx(INDICATORS_5K_XLSX)
        low_weight_keys = [
            k for k, v in problem.weights.items() if v <= UNOBSERVED_WEIGHT
        ]
        assert len(low_weight_keys) > 0, "5k fixture 应至少包含 unobserved 行"

        elapsed, residual_rows = _end_to_end(problem)
        assert elapsed < BUDGET_5K_SEC
        assert any(r.unobserved for r in residual_rows)

    def test_priority_distribution_has_high(self):
        """5k fixture 含 ~3% 越红线行 → high 优先级至少若干条。"""

        problem = _build_problem_from_xlsx(INDICATORS_5K_XLSX)

        elapsed, residual_rows = _end_to_end(problem)
        counts = {HIGH: 0, MED: 0, LOW: 0}
        for r in residual_rows:
            counts[r.priority or LOW] += 1

        assert elapsed < BUDGET_5K_SEC
        assert counts[HIGH] > 0, f"5k fixture 应至少产生 1 条 high 优先级；分布：{counts}"


# ---------------- 边界用例 ----------------


class TestBenchEdge:
    def test_empty_problem_solve(self):
        empty = Problem()
        result = solve(empty)
        assert result.fitted_baselines == {}

    def test_observed_weight_default(self):
        """正常观测 → weight=1.0；缺字段 → weight=0.1。"""

        problem = _build_problem_from_xlsx(INDICATORS_1K_XLSX)

        # 抽查若干 key
        all_observed = all(
            v >= OBSERVED_WEIGHT - 1e-9 or v <= UNOBSERVED_WEIGHT + 1e-9
            for v in problem.weights.values()
        )
        assert all_observed, "权重应仅取 {0.1, 1.0}"

    def test_fixture_shape(self):
        """fixture 形状契约（防止误改文件后回归）。"""

        df = pd.read_excel(INDICATORS_1K_XLSX)
        assert len(df) == 1000
        # 5 科室 × 5 病种 × 40 月
        assert df["department_code"].nunique() == 5
        assert df["disease_icd10"].nunique() == 5
        assert df["month"].nunique() == 40
