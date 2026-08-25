"""bound 一致性预检测试：合法/非法 bound、多条 bound 取最严、冲突报 infeasible。

设计
====

覆盖：
1. **合法单条 bound** 直接通过；
2. **单条冲突 bound**（lower > upper）→ 列入 infeasible；
3. **多条同名 bound 取最严**：lower ↑ + upper ↓；
4. **多条混合**：同名多条 + 单边 bound 的组合；
5. **unit 不一致**：多条同名但 unit 不同 → 保留首个 unit + 记录 conflict；
6. **空 bound**（lower/upper 都 None）→ 记录为 conflict；
7. **solver.fit 集成**：预检后传给 ``scipy.least_squares`` 不抛错，
   ``infeasible_bounds`` 字段保留冲突条目；
8. **结构性** ``to_dict()`` 返回含 valid/infeasible/conflicts 三键。
"""

from __future__ import annotations

import pytest

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import build_problem, load_indicators, load_policy
from field_qc_check.dsl.problem import Bound
from field_qc_check.solver.bounds import (
    BoundConflict,
    BoundValidation,
    validate_bounds,
)
from field_qc_check.solver.fit import (
    InfeasibleBound,
    _validate_bounds,
    solve,
)


# ---------------- helpers ----------------


def _bound(indicator: str, lower=None, upper=None, unit: str = "percent") -> Bound:
    return Bound(indicator=indicator, lower=lower, upper=upper, unit=unit)


# ---------------- 1. 合法单条 bound ----------------


class TestLegalSingleBound:
    def test_lower_and_upper(self):
        bounds = [_bound("x", lower=0.0, upper=100.0)]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.infeasible == []
        assert result.conflicts == []
        assert result.valid[0].indicator == "x"
        assert result.valid[0].lower == 0.0
        assert result.valid[0].upper == 100.0

    def test_only_lower(self):
        bounds = [_bound("x", lower=10.0)]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower == 10.0
        assert result.valid[0].upper is None

    def test_only_upper(self):
        bounds = [_bound("x", upper=50.0)]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower is None
        assert result.valid[0].upper == 50.0

    def test_lower_equals_upper(self):
        bounds = [_bound("x", lower=10.0, upper=10.0)]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.infeasible == []

    def test_empty_input(self):
        result = validate_bounds([])
        assert result.valid == []
        assert result.infeasible == []
        assert result.conflicts == []


# ---------------- 2. 单条冲突 bound ----------------


class TestSingleConflict:
    def test_lower_greater_than_upper(self):
        bounds = [_bound("x", lower=50.0, upper=10.0)]
        result = validate_bounds(bounds)
        assert result.valid == []
        assert len(result.infeasible) == 1
        assert isinstance(result.infeasible[0], InfeasibleBound)
        assert result.infeasible[0].indicator == "x"
        assert result.infeasible[0].reason == "lower > upper"

    def test_mix_legal_and_conflict(self):
        bounds = [
            _bound("x", lower=50.0, upper=10.0),  # conflict
            _bound("y", lower=0.0, upper=100.0),  # ok
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].indicator == "y"
        assert len(result.infeasible) == 1
        assert result.infeasible[0].indicator == "x"

    def test_conflict_only_one_side_present(self):
        """仅 lower 或仅 upper 不会出现冲突。"""
        bounds = [
            _bound("x", lower=10.0),  # only lower
            _bound("y", upper=50.0),  # only upper
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 2
        assert result.infeasible == []


# ---------------- 3. 多条同名 bound 取最严 ----------------


class TestStrictestMultipleBounds:
    def test_two_bounds_same_indicator_lower_higher_wins(self):
        bounds = [
            _bound("x", lower=10.0, upper=100.0),
            _bound("x", lower=20.0, upper=80.0),  # 更严
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower == 20.0  # max(10, 20)
        assert result.valid[0].upper == 80.0  # min(100, 80)

    def test_three_bounds_same_indicator(self):
        bounds = [
            _bound("x", lower=0.0, upper=100.0),
            _bound("x", lower=30.0, upper=70.0),
            _bound("x", lower=20.0, upper=90.0),
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower == 30.0  # max
        assert result.valid[0].upper == 70.0  # min

    def test_strictest_creates_conflict_after_merge(self):
        """多条 bound 取最严后 lower > upper → 整组冲突。"""
        bounds = [
            _bound("x", lower=10.0, upper=50.0),
            _bound("x", lower=60.0, upper=80.0),  # lower=60 > upper=50
        ]
        result = validate_bounds(bounds)
        # 合并后 lower=60, upper=50 → 冲突
        assert result.valid == []
        assert len(result.infeasible) == 1
        assert result.infeasible[0].indicator == "x"
        assert result.infeasible[0].lower == 60.0
        assert result.infeasible[0].upper == 50.0

    def test_strictest_with_partial_none(self):
        """同名 bound 中一条有 lower、另一条仅 upper → 合并时保留最严单边。"""
        bounds = [
            _bound("x", lower=20.0, upper=80.0),
            _bound("x", upper=50.0),  # only upper
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower == 20.0  # max of [20]
        assert result.valid[0].upper == 50.0  # min of [80, 50]


# ---------------- 4. 不同 indicator 不互相影响 ----------------


class TestMultipleIndicators:
    def test_independent_indicators(self):
        bounds = [
            _bound("x", lower=0.0, upper=100.0),
            _bound("y", lower=10.0, upper=50.0),
            _bound("z", lower=5.0, upper=20.0),
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 3
        inds = {b.indicator for b in result.valid}
        assert inds == {"x", "y", "z"}

    def test_mix_strictest_and_independent(self):
        bounds = [
            _bound("x", lower=10.0, upper=100.0),
            _bound("x", lower=20.0, upper=80.0),  # x strictest
            _bound("y", lower=50.0, upper=10.0),  # y conflict
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].indicator == "x"
        assert result.valid[0].lower == 20.0
        assert result.valid[0].upper == 80.0
        assert len(result.infeasible) == 1
        assert result.infeasible[0].indicator == "y"


# ---------------- 5. unit 不一致 + 空 bound ----------------


class TestEdgeCases:
    def test_unit_mismatch_recorded_as_conflict(self):
        bounds = [
            _bound("x", lower=0.0, upper=100.0, unit="percent"),
            _bound("x", lower=10.0, upper=80.0, unit="count"),  # unit 不一致
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].unit == "percent"  # 取首个
        # 至少一条 conflict：unit 不一致
        assert any("unit_mismatch" in c.reason for c in result.conflicts)

    def test_empty_bound_recorded_as_conflict(self):
        """lower/upper 都为 None 的 bound（看似冗余）记录为 conflict。"""
        bounds = [
            _bound("x", lower=0.0, upper=100.0),
            _bound("x"),  # both None
        ]
        result = validate_bounds(bounds)
        assert len(result.valid) == 1
        assert result.valid[0].lower == 0.0
        assert any(c.reason == "duplicate_zero_interval" for c in result.conflicts)


# ---------------- 6. solver.fit 集成 ----------------


class TestFitIntegration:
    def test_fit_uses_validate_bounds(self):
        """``solver.fit.solve`` 入口已委托给 ``validate_bounds``，
        infeasible_bounds 字段正确列出冲突。"""
        from field_qc_check.solver.bounds import validate_bounds as new_validate

        # 直接调旧入口 → 与新入口等价
        bounds = [
            _bound("x", lower=50.0, upper=10.0),
            _bound("y", lower=0.0, upper=100.0),
        ]
        old_valid, old_infeasible = _validate_bounds(bounds)
        new_result = new_validate(bounds)
        assert [b.indicator for b in old_valid] == [b.indicator for b in new_result.valid]
        assert [b.indicator for b in old_infeasible] == [b.indicator for b in new_result.infeasible]

    def test_fit_with_conflict_does_not_raise(self):
        """含冲突 bound 的 Problem 求解不抛错，冲突条目进 infeasible_bounds。"""
        from pathlib import Path

        fixtures = Path(__file__).parent / "fixtures"
        indicators_path = fixtures / "indicators.xlsx"
        policy_path = fixtures / "policy.json"

        rows, _ = load_indicators(indicators_path)
        policy = load_policy(policy_path)
        spec = build_problem(rows, policy, baseline_window=6)

        # 注入一条冲突 bound
        conflict_bound = _bound("avg_los_days", lower=20.0, upper=5.0, unit="days")
        spec.bounds.append(conflict_bound)

        problem = build_factory_dispatch(spec)
        result = solve(problem)
        # 至少有一条 infeasible
        assert any(b.indicator == "avg_los_days" for b in result.infeasible_bounds)


# ---------------- 7. 结构化返回 / 序列化 ----------------


class TestSerialization:
    def test_to_dict_has_three_keys(self):
        bounds = [
            _bound("x", lower=50.0, upper=10.0),
            _bound("y", lower=0.0, upper=100.0),
        ]
        result = validate_bounds(bounds)
        d = result.to_dict()
        assert set(d.keys()) == {"valid", "infeasible", "conflicts"}
        assert len(d["infeasible"]) == 1
        assert d["infeasible"][0]["reason"] == "lower > upper"

    def test_bound_conflict_to_dict(self):
        c = BoundConflict(indicator="x", lower=10.0, upper=20.0, unit="count", reason="test")
        d = c.to_dict()
        assert d["indicator"] == "x"
        assert d["reason"] == "test"

    def test_bound_validation_default_empty(self):
        v = BoundValidation()
        assert v.valid == []
        assert v.infeasible == []
        assert v.conflicts == []


# ---------------- 8. 笛卡尔守卫：合并 × 单边 × 冲突 ----------------


# 笛卡尔维度：
# - 多条同名 bound：strictest / merge_with_partial / merge_into_conflict
# - 单边 / 双边：only_lower / only_upper / both_sides
# - 数量：1 条 / 2 条 / 3 条

@pytest.mark.parametrize(
    "bounds_factory,expected_valid_count,expected_infeasible_count,expected_lower,expected_upper",
    [
        # 单条 bound：单边 / 双边
        (lambda: [_bound("x", lower=10.0, upper=100.0)], 1, 0, 10.0, 100.0),
        (lambda: [_bound("x", lower=10.0)], 1, 0, 10.0, None),
        (lambda: [_bound("x", upper=100.0)], 1, 0, None, 100.0),
        # 单条冲突
        (lambda: [_bound("x", lower=50.0, upper=10.0)], 0, 1, None, None),
        # 多条同名：取最严
        (
            lambda: [
                _bound("x", lower=10.0, upper=100.0),
                _bound("x", lower=20.0, upper=80.0),
            ],
            1, 0, 20.0, 80.0,
        ),
        (
            lambda: [
                _bound("x", lower=0.0, upper=100.0),
                _bound("x", lower=30.0, upper=70.0),
                _bound("x", lower=20.0, upper=90.0),
            ],
            1, 0, 30.0, 70.0,
        ),
        # 多条同名 + 单边
        (
            lambda: [
                _bound("x", lower=20.0, upper=80.0),
                _bound("x", upper=50.0),
            ],
            1, 0, 20.0, 50.0,
        ),
        # 多条同名合并成冲突
        (
            lambda: [
                _bound("x", lower=10.0, upper=50.0),
                _bound("x", lower=60.0, upper=80.0),
            ],
            0, 1, None, None,
        ),
    ],
    ids=[
        "single_both_sides",
        "single_only_lower",
        "single_only_upper",
        "single_conflict",
        "two_strictest",
        "three_strictest",
        "strictest_with_only_upper",
        "two_merge_into_conflict",
    ],
)
def test_validate_bounds_cartesian(
    bounds_factory,
    expected_valid_count,
    expected_infeasible_count,
    expected_lower,
    expected_upper,
):
    """笛卡尔守卫：多条同名 × 单边 / 双边 × 冲突 / 通过 共 8 组合。"""
    bounds = bounds_factory()
    result = validate_bounds(bounds)
    assert len(result.valid) == expected_valid_count
    assert len(result.infeasible) == expected_infeasible_count
    if expected_valid_count == 1:
        assert result.valid[0].lower == expected_lower
        assert result.valid[0].upper == expected_upper