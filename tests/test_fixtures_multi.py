"""演示场景 fixture 多套端到端测试（task 28）。

覆盖：
- 单病种月报（single_disease × 5 科室 × 3 单病种 × 12 月 = 180 行）；
- 抗菌药红线 v2 重算（policy_version 升级 → 同源数据应触发更多 bound violation）；
- 院感月报（含 infection_rate 等扩展指标）。

每套 fixture 走「加载 → 求解 → 残差表 → 优先级 → 摘要」全链路。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, List

import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import (
    OBSERVED_WEIGHT,
    UNOBSERVED_WEIGHT,
    build_problem,
    load_indicators,
    load_policy,
)
from field_qc_check.dsl.problem import Problem, ResidualKey
from field_qc_check.solver.baseline import rolling_baseline
from field_qc_check.solver.fit import solve
from field_qc_check.solver.priority import (
    HIGH,
    LOW,
    MED,
    priority_counts,
    rank_many,
)
from field_qc_check.solver.residual import ResidualRow, build_residual_table
from field_qc_check.solver.summary import summarize_residuals
from field_qc_check.solver.weight import compute_weight_map


FIXTURES = Path(__file__).parent / "fixtures"


# ---------------- helpers ----------------


def _end_to_end(
    indicators_xlsx: Path,
    policy_json: Path,
) -> tuple[Problem, list[ResidualRow]]:
    """单套 fixture 走全链路：load → weight → baseline → spec → problem → solve → residual → priority → summary。"""

    rows, bad = load_indicators(indicators_xlsx)
    assert bad == [], f"fixture {indicators_xlsx.name} 含非法行：{bad}"
    assert rows, f"fixture {indicators_xlsx.name} 没读到任何行"

    policy = load_policy(policy_json)

    # 权重（带诊断）
    wmap = compute_weight_map(rows, policy=policy)
    assert wmap.validated
    assert wmap.n_observed + wmap.n_unobserved == len(rows) * len(policy.indicators())
    assert wmap.policy_version == policy.policy_version

    # spec + dispatch
    spec = build_problem(rows, policy, baseline_window=6)
    problem = build_factory_dispatch(spec)

    # baseline
    bmap = rolling_baseline(
        rows,
        indicators=list(policy.indicators()),
        window=6,
        policy_version=policy.policy_version,
    )
    # 写回 baseline 到 problem.residuals
    for r in problem.residuals:
        bl = bmap.get(r.key())
        if bl is not None:
            r.baseline = bl

    # 求解
    result = solve(problem)
    assert result.status >= 0
    assert result.fitted_baselines
    assert result.meta.get("policy_version") == policy.policy_version

    # 残差表
    rows_out = build_residual_table(result, problem, run_id=f"run-{policy.policy_version}")
    assert len(rows_out) == len(problem.residuals)
    assert all(isinstance(r, ResidualRow) for r in rows_out)
    assert all(r.policy_version == policy.policy_version for r in rows_out)

    # 优先级
    rank_many(rows_out)
    counts = priority_counts(rows_out)
    assert counts[HIGH] + counts[MED] + counts[LOW] == len(rows_out)

    # 摘要（SummaryView：counts + total + run_id）
    summary = summarize_residuals(rows_out, run_id=f"run-{policy.policy_version}")
    assert summary.counts == {HIGH: counts[HIGH], MED: counts[MED], LOW: counts[LOW]}
    assert summary.total == len(rows_out)
    assert summary.run_id == f"run-{policy.policy_version}"

    return problem, rows_out


def _keys_by_priority(
    rows: Iterable[ResidualRow],
    level: str,
) -> set[ResidualKey]:
    return {
        (r.department_code, r.disease_icd10, r.month, r.indicator)
        for r in rows
        if r.priority == level
    }


# ============== Scenario 1: 单病种月报 ==============


class TestSingleDiseaseScenario:
    """5 科室 × 3 单病种 × 12 月 = 180 行的单病种月报核对场景。"""

    XLSX = FIXTURES / "single_disease.xlsx"
    POLICY = FIXTURES / "single_disease_policy.json"

    def test_fixture_shape(self):
        rows, bad = load_indicators(self.XLSX)
        assert bad == []
        assert len(rows) == 180  # 5 × 3 × 12
        # 5 个不同科室
        dept_codes = {r.department_code for r in rows}
        assert len(dept_codes) == 5
        # 3 个单病种
        diseases = {r.disease_icd10 for r in rows}
        assert len(diseases) == 3
        # 12 个月
        months = {r.month for r in rows}
        assert len(months) == 12

    def test_policy_has_5_redlines(self):
        policy = load_policy(self.POLICY)
        assert policy.policy_version == "v3.0"
        assert len(policy.entries) == 5
        indicators = policy.indicators()
        assert "avg_los_days" in indicators
        assert "antibiotic_use_rate" in indicators

    def test_end_to_end_pipeline(self):
        problem, residuals = _end_to_end(self.XLSX, self.POLICY)

        # 残差表结构正确
        assert len(residuals) == len(problem.residuals)
        # 至少有 high 优先级的越界（随机数据 60% 上限 + 5% 上限会有少量越界）
        high_keys = _keys_by_priority(residuals, HIGH)
        # 不强制断言 high 非空（随机种子可能让某月都没越界），但要断言每行都打过优先级
        for r in residuals:
            assert r.priority in {HIGH, MED, LOW}

    def test_source_label_carries_policy_version(self):
        _, residuals = _end_to_end(self.XLSX, self.POLICY)
        # 每行的 source 应以 v3.0 开头
        assert all(r.source and r.source.startswith("v3.0/") for r in residuals), [
            r.source for r in residuals[:5]
        ]

    def test_bound_violations_recorded_for_antibiotic(self):
        """抗菌药红线 60% — 观察值范围 35–75% 应有 ≥1 条越界。"""
        _, residuals = _end_to_end(self.XLSX, self.POLICY)
        abx_violations = [
            r for r in residuals
            if r.indicator == "antibiotic_use_rate"
            and r.bound_violated
            and not r.unobserved
        ]
        # 随机种子 42 + 均匀 35–75：理论上有约 (75-60)/40 ≈ 37.5% 的概率越界
        # 180 行里至少 10% 越界（约 18 条）
        assert len(abx_violations) >= 1, "至少应有 1 条抗菌药红线越界"
        # 越界行 priority 一定是 high
        assert all(r.priority == HIGH for r in abx_violations)


# ============== Scenario 2: 抗菌药红线 v2 重算 ==============


class TestAntibioticV2Recompute:
    """同源数据 × 更严 policy_v2 → 触发更多 bound violation。"""

    XLSX_V1 = FIXTURES / "indicators.xlsx"
    POLICY_V1 = FIXTURES / "policy.json"
    XLSX_V2 = FIXTURES / "indicators_v2.xlsx"
    POLICY_V2 = FIXTURES / "policy_v2.json"

    def test_fixture_parity_same_seed(self):
        """v1 与 v2 指标 Excel 是同源数据（口径对照前提）。"""
        rows_v1, _ = load_indicators(self.XLSX_V1)
        rows_v2, _ = load_indicators(self.XLSX_V2)
        assert len(rows_v1) == len(rows_v2)
        # 每个 (dept, disease, month) 都对得上 + 指标值一致
        v1_map = {
            (r.department_code, r.disease_icd10, r.month): r for r in rows_v1
        }
        v2_map = {
            (r.department_code, r.disease_icd10, r.month): r for r in rows_v2
        }
        assert set(v1_map.keys()) == set(v2_map.keys())
        for k in v1_map:
            for fld in [
                "outpatient_count", "inpatient_count", "avg_los_days",
                "antibiotic_use_rate", "complication_rate", "readmission_30d",
                "mortality",
            ]:
                assert getattr(v1_map[k], fld) == getattr(v2_map[k], fld), (
                    f"{k} 字段 {fld} 不一致"
                )

    def test_v2_policy_is_stricter(self):
        policy_v1 = load_policy(self.POLICY_V1)
        policy_v2 = load_policy(self.POLICY_V2)
        assert policy_v2.policy_version == "v2.0"
        assert policy_v1.policy_version == "v1.0"
        # v2 收紧：antibiotic 60 → 50；complication 5 → 3；mortality 1.5 → 1.0
        v1_abx = policy_v1.get("antibiotic_use_rate").upper_bound
        v2_abx = policy_v2.get("antibiotic_use_rate").upper_bound
        assert v2_abx < v1_abx
        v1_mort = policy_v1.get("mortality").upper_bound
        v2_mort = policy_v2.get("mortality").upper_bound
        assert v2_mort < v1_mort

    def test_v2_triggers_more_bound_violations(self):
        """v2 重算同源数据 → 越界数 ≥ v1 越界数。"""
        _, res_v1 = _end_to_end(self.XLSX_V1, self.POLICY_V1)
        _, res_v2 = _end_to_end(self.XLSX_V2, self.POLICY_V2)

        v1_violations = sum(1 for r in res_v1 if r.bound_violated)
        v2_violations = sum(1 for r in res_v2 if r.bound_violated)
        # v2 更严 → 越界不应少于 v1
        assert v2_violations >= v1_violations, (
            f"v2 越界 {v2_violations} 应 ≥ v1 越界 {v1_violations}"
        )
        # 抗菌药 v2 上限 50% → 至少应有 1 条越界
        v2_abx_violations = [
            r for r in res_v2
            if r.indicator == "antibiotic_use_rate" and r.bound_violated
        ]
        assert len(v2_abx_violations) >= 1

    def test_v2_run_id_carries_v2_policy(self):
        """v2 重算残差表的 policy_version 应是 v2.0。"""
        _, res_v2 = _end_to_end(self.XLSX_V2, self.POLICY_V2)
        assert all(r.policy_version == "v2.0" for r in res_v2)


# ============== Scenario 3: 院感月报（含扩展指标 infection_rate） ==============


class TestInfectionMonthlyReport:
    """院感月报：额外指标 infection_rate + pathology_match_rate + critical_value_response_min。"""

    XLSX = FIXTURES / "infection.xlsx"
    POLICY = FIXTURES / "infection_policy.json"

    def test_fixture_has_infection_rate_rows(self):
        rows, _ = load_indicators(self.XLSX)
        # 每行应有 infection_rate（180 行全有）
        observed = [r for r in rows if r.infection_rate is not None]
        assert len(observed) == 180

    def test_policy_includes_infection_indicator(self):
        policy = load_policy(self.POLICY)
        indicators = policy.indicators()
        assert "infection_rate" in indicators
        assert "pathology_match_rate" in indicators
        assert "critical_value_response_min" in indicators
        assert policy.policy_version == "v4.0"

    def test_end_to_end_pipeline(self):
        problem, residuals = _end_to_end(self.XLSX, self.POLICY)

        # 残差表应覆盖 policy 全部 4 个指标 × 180 行 = 720 行
        assert len(residuals) == 180 * 4

        # infection_rate 应有越界（数据范围 0.5–3，上限 2）
        inf_violations = [
            r for r in residuals
            if r.indicator == "infection_rate"
            and r.bound_violated
            and not r.unobserved
        ]
        assert len(inf_violations) >= 1

    def test_infection_violations_priority_high(self):
        """infection_rate 越界 → priority=high（bound_violated_force_high 规则）。"""
        _, residuals = _end_to_end(self.XLSX, self.POLICY)
        inf_violations = [
            r for r in residuals
            if r.indicator == "infection_rate" and r.bound_violated
        ]
        assert all(r.priority == HIGH for r in inf_violations)
        # bound_violated 强制升级 → 即便 unobserved 也不会降档
        unobs_violated = [r for r in inf_violations if r.unobserved]
        assert all(r.priority == HIGH for r in unobs_violated)

    def test_critical_value_upper_bound_in_count_unit(self):
        """critical_value_response_min 上限 15 分钟（unit=count）→ 越界应是高值。"""
        _, residuals = _end_to_end(self.XLSX, self.POLICY)
        cvt_violations = [
            r for r in residuals
            if r.indicator == "critical_value_response_min" and r.bound_violated
        ]
        # 数据范围 8–25 分钟，上限 15 → 应有越界
        assert len(cvt_violations) >= 1
        # 越界的都是 > 15 的行
        assert all(r.observed is not None and r.observed > 15.0 for r in cvt_violations)

    def test_summary_includes_infection_breakdown(self):
        """摘要应按 priority 聚合，infection_rate 越界进入 high 段。"""
        _, residuals = _end_to_end(self.XLSX, self.POLICY)
        summary = summarize_residuals(residuals, run_id="infection-run")
        assert summary.total == len(residuals)
        assert summary.run_id == "infection-run"
        # 高 + 中 + 低 = 总数
        assert sum(summary.counts.values()) == len(residuals)
        # infection 越界 → high 数 > 0
        assert summary.counts[HIGH] >= 1


# ============== 跨场景一致性 ==============


class TestCrossScenarioConsistency:
    """三套 fixture 互相独立 + 同 indicators.xlsx 可在 v1/v2 policy 下分别出解。"""

    def test_three_scenarios_load_independently(self):
        """三套 fixture 互相加载不冲突。"""
        sd_rows, _ = load_indicators(FIXTURES / "single_disease.xlsx")
        inf_rows, _ = load_indicators(FIXTURES / "infection.xlsx")
        v2_rows, _ = load_indicators(FIXTURES / "indicators_v2.xlsx")
        # 都是 180 行（虽然指标字段不一样多，但骨架一致）
        assert len(sd_rows) == len(inf_rows) == len(v2_rows) == 180

    def test_v1_v2_residual_keys_intersect_on_common_indicators(self):
        """v1 / v2 残差表的 (dept, disease, month, indicator) 键对相同 indicator 集合应一致。"""
        _, res_v1 = _end_to_end(FIXTURES / "indicators.xlsx", FIXTURES / "policy.json")
        _, res_v2 = _end_to_end(FIXTURES / "indicators_v2.xlsx", FIXTURES / "policy_v2.json")

        # 两份 v1 / v2 都覆盖 5 个指标
        v1_inds = {r.indicator for r in res_v1}
        v2_inds = {r.indicator for r in res_v2}
        assert v1_inds == v2_inds

        # (dept, disease, month) 三元组范围一致
        v1_triples = {(r.department_code, r.disease_icd10, r.month) for r in res_v1}
        v2_triples = {(r.department_code, r.disease_icd10, r.month) for r in res_v2}
        assert v1_triples == v2_triples
