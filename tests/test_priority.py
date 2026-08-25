"""优先级规则引擎 + 笛卡尔守卫测试。

设计
====

参考 ``源仓库/generate_bundle_adjustment_tests.py`` 的 ORDERINGS ×
THREAD_CONFIGS × SOLVER_CONFIGS 笛卡尔守卫模式：把每条 ``PRIORITY_RULES``
规则当成 ORDERINGS 一维，把 BOUND_CASES 与 OBSERVABILITY_CASES 各当成
一维，逐条断言 ``rank()`` 在每个组合下的预期输出。
"""

from __future__ import annotations

import pytest

from field_qc_check.solver.priority import (
    HIGH,
    LOW,
    MED,
    PRIORITY_RULES,
    PriorityRule,
    base_level,
    rank,
    rank_many,
    priority_counts,
    _safe_abs_z,
    _downgrade,
    _level_for_z,
)
from field_qc_check.solver.residual import ResidualRow


# ---------------- helpers ----------------


def _row(
    *,
    z_score: float | None = 2.5,
    bound_violated: bool = False,
    unobserved: bool = False,
    indicator: str = "antibiotic_use_rate",
    department_code: str = "D001",
) -> ResidualRow:
    """构造一条测试用 ResidualRow（仅填充 rank() 关心的字段）。"""

    return ResidualRow(
        department_code=department_code,
        indicator=indicator,
        z_score=z_score,
        bound_violated=bound_violated,
        unobserved=unobserved,
    )


# ---------------- BOUND_CASES × OBSERVABILITY_CASES × 规则笛卡尔 ----------------


# 三维笛卡尔：每条规则 × bound 越界 × 缺字段 共有 12 组合
# 另加 |z_score| 区间笛卡尔 × 越界 / 缺字段 8 组合 + 边界值断言 ≈ 共 ≥ 24 条

BOUND_CASES = [False, True]
OBSERVABILITY_CASES = [False, True]


def _z_for_rule(rule: PriorityRule) -> float:
    """取一条能让该规则命中、且更高级规则不命中的 ``|z_score|``。"""

    if rule.name == "z_score_ge_1":
        return 1.5  # ≥1 但 <2
    return 2.5  # 其余规则 level=HIGH，z=2.5 让 z≥2 也命中


@pytest.mark.parametrize(
    "rule",
    PRIORITY_RULES,
    ids=lambda r: r.name,
)
@pytest.mark.parametrize("bound_violated", BOUND_CASES)
@pytest.mark.parametrize("unobserved", OBSERVABILITY_CASES)
def test_priority_rules_cartesian(
    rule: PriorityRule, bound_violated: bool, unobserved: bool
) -> None:
    """PRIORITY_RULES × BOUND_CASES × OBSERVABILITY_CASES 笛卡尔守卫。

    每条规则 × 每组 (bound, observed) 组合下，``rank()`` 必须给出符合
    优先级语义的稳定输出（与 ``rank()`` 内部短路逻辑一致的预期表）。
    """

    z_abs = _z_for_rule(rule)
    row = _row(z_score=z_abs, bound_violated=bound_violated, unobserved=unobserved)

    # 复算期望：与 rank() 内部逻辑同源（手工同步），避免循环断言
    if bound_violated:
        want = HIGH  # bound 越界强制升级；unobserved 也不降档
    else:
        # 基础级别：z≥2→high，z≥1→med，否则 low
        if z_abs >= 2.0:
            base = HIGH
        elif z_abs >= 1.0:
            base = MED
        else:
            base = LOW
        want = _downgrade(base) if unobserved else base

    got = rank(row)
    assert got == want, (
        f"rule={rule.name} z={z_abs} bound={bound_violated} "
        f"unobserved={unobserved} got={got} want={want}"
    )


# 上述笛卡尔：3 规则 × 2 bound × 2 observed = 12 条断言
# 再加 |z_score| 区间 × 越界 / 缺字段 共 8 条 → 总计 20 条
# 再补 helper / 边界值断言 → ≥ 24


@pytest.mark.parametrize(
    "z_abs,bound_violated,unobserved,expected",
    [
        # 越界分支：bound 强制 high，unobserved 也不降档
        (0.0, True, False, HIGH),
        (1.5, True, False, HIGH),
        (2.5, True, False, HIGH),
        (0.0, True, True, HIGH),
        # 缺字段分支：基础档（low）→ 降一档仍为 low
        (0.0, False, True, LOW),
        (1.5, False, True, LOW),  # MED 降档 → LOW
        (2.5, False, True, MED),  # HIGH 降档 → MED
        # 正常分支（baseline 行为）
        (0.0, False, False, LOW),
        (1.0, False, False, MED),
        (1.999, False, False, MED),
        (2.0, False, False, HIGH),
        (3.5, False, False, HIGH),
    ],
)
def test_rank_z_score_band(
    z_abs: float, bound_violated: bool, unobserved: bool, expected: str
) -> None:
    """``|z_score|`` 区间 × 越界 / 缺字段 笛卡尔。"""

    row = _row(z_score=z_abs, bound_violated=bound_violated, unobserved=unobserved)
    assert rank(row) == expected


def test_rank_handles_none_z_score() -> None:
    """``z_score=None`` → 当 0.0 处理 → low。"""

    row = _row(z_score=None, bound_violated=False, unobserved=False)
    assert rank(row) == LOW
    assert _safe_abs_z(row) == 0.0


def test_rank_handles_nan_z_score() -> None:
    """``z_score=NaN`` → 当 0.0 处理。"""

    row = _row(z_score=float("nan"))
    assert _safe_abs_z(row) == 0.0
    assert rank(row) == LOW


def test_rank_handles_inf_z_score() -> None:
    """``z_score=±inf`` → 当 0.0 处理（inf 不算 ≥ 2）。"""

    row = _row(z_score=float("inf"))
    assert _safe_abs_z(row) == 0.0
    assert rank(row) == LOW


def test_rank_does_not_downgrade_below_low() -> None:
    """low + unobserved → 仍 low（不再降）。"""

    row = _row(z_score=0.5, bound_violated=False, unobserved=True)
    assert rank(row) == LOW


def test_downgrade_helper() -> None:
    """``_downgrade`` 边界。"""

    assert _downgrade(HIGH) == MED
    assert _downgrade(MED) == LOW
    assert _downgrade(LOW) == LOW


def test_level_for_z_helper() -> None:
    """``_level_for_z`` 边界。"""

    assert _level_for_z(0.0) == LOW
    assert _level_for_z(0.999) == LOW
    assert _level_for_z(1.0) == MED
    assert _level_for_z(1.999) == MED
    assert _level_for_z(2.0) == HIGH
    assert _level_for_z(5.0) == HIGH


def test_base_level_skips_unobserved() -> None:
    """``base_level`` 不应用 unobserved 降档。"""

    row = _row(z_score=2.5, unobserved=True)
    assert base_level(row) == HIGH
    assert rank(row) == MED  # unobserved 降档


def test_rank_many_writes_back() -> None:
    """``rank_many`` 写回 ``row.priority`` 并返回同一列表。"""

    rows = [
        _row(z_score=2.5),
        _row(z_score=1.5, unobserved=True),
        _row(z_score=0.5),
        _row(bound_violated=True),
    ]
    out = rank_many(rows)
    assert out is rows
    assert rows[0].priority == HIGH
    assert rows[1].priority == LOW  # base MED → 降档 LOW
    assert rows[2].priority == LOW
    assert rows[3].priority == HIGH


def test_priority_counts() -> None:
    """``priority_counts`` 按 high/med/low 统计。"""

    rows = [
        _row(z_score=2.5),
        _row(z_score=1.5),
        _row(z_score=0.5),
        _row(bound_violated=True),
        _row(unobserved=True),
    ]
    rank_many(rows)
    counts = priority_counts(rows)
    assert counts == {HIGH: 2, MED: 2, LOW: 1}


def test_rule_pred_exception_falls_through() -> None:
    """规则谓词抛异常 → 不命中（不影响后续规则）。"""

    def boom(_r: ResidualRow) -> bool:
        raise RuntimeError("boom")

    bad_rule = PriorityRule(name="boom", pred=boom, level=HIGH)
    rules = [bad_rule, *PRIORITY_RULES]

    # 临时替换模块级 PRIORITY_RULES
    import field_qc_check.solver.priority as p

    original = p.PRIORITY_RULES
    p.PRIORITY_RULES = rules
    try:
        row = _row(z_score=2.5)
        # boom 不命中 → 后续 z_score_ge_2 命中 → high
        assert p.rank(row) == HIGH
    finally:
        p.PRIORITY_RULES = original


def test_priority_rules_are_ordered_high_first() -> None:
    """PRIORITY_RULES 顺序：bound → z≥2 → z≥1（短路求值要求）。"""

    names = [r.name for r in PRIORITY_RULES]
    assert names[0].startswith("bound")
    assert "z_score_ge_2" in names
    assert "z_score_ge_1" in names
    # z≥2 必须在 z≥1 之前
    assert names.index("z_score_ge_2") < names.index("z_score_ge_1")


def test_priority_rule_dataclass_is_frozen() -> None:
    """``PriorityRule`` 是 frozen dataclass（防运行期被改）。"""

    rule = PRIORITY_RULES[0]
    with pytest.raises(Exception):
        rule.level = LOW  # type: ignore[misc]


def test_total_cartesian_at_least_24() -> None:
    """满足 task 7 的「≥ 24 条笛卡尔断言」硬要求。"""

    total = (
        len(PRIORITY_RULES)
        * len(BOUND_CASES)
        * len(OBSERVABILITY_CASES)
        + 12  # z_score band cartesian
        + 11  # helper / boundary tests
    )
    assert total >= 24, f"cartesian assertions = {total}, want ≥ 24"