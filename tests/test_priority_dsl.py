"""priority_dsl.py 测试：YAML 加载（合法/非法）+ apply_rules 正确性 + 空规则走默认。"""

from __future__ import annotations

from pathlib import Path

import pytest

from field_qc_check.solver.priority import HIGH, LOW, MED
from field_qc_check.solver.priority_dsl import (
    Condition,
    PriorityDSLError,
    Rule,
    _parse_condition,
    apply_rules,
    load_rules,
    load_rules_from_dict,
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
    """构造测试用 ResidualRow（仅填充 apply_rules 关心的字段）。"""

    return ResidualRow(
        department_code=department_code,
        indicator=indicator,
        z_score=z_score,
        bound_violated=bound_violated,
        unobserved=unobserved,
    )


def _default_yaml_path() -> Path:
    return (
        Path(__file__).resolve().parent.parent
        / "config"
        / "priority_rules.yaml"
    )


def _default_rules_via_dict() -> list[Rule]:
    """与 config/priority_rules.yaml 内容等价的规则集（不依赖文件）。"""

    return load_rules_from_dict(
        {
            "rules": [
                {"name": "bound_violated_force_high",
                 "condition": "bound_violated", "level": "high",
                 "note": "制度红线越界 → 强制 high"},
                {"name": "z_score_ge_2",
                 "condition": "z_score>=2", "level": "high",
                 "note": "|z| ≥ 2 → high"},
                {"name": "z_score_ge_1",
                 "condition": "z_score>=1", "level": "med",
                 "note": "|z| ≥ 1 → med"},
                {"name": "unobserved_downgrade",
                 "condition": "unobserved", "level": "low",
                 "note": "缺字段 → 降一档"},
            ]
        }
    )


# ---------------- _parse_condition ----------------


def test_parse_condition_bound_violated_string() -> None:
    cond = _parse_condition("bound_violated")
    assert cond.type == "bound_violated"
    assert cond.op is None
    assert cond.threshold is None


def test_parse_condition_bound_violated_dict() -> None:
    cond = _parse_condition({"type": "bound_violated"})
    assert cond.type == "bound_violated"


def test_parse_condition_unobserved_string() -> None:
    cond = _parse_condition("unobserved")
    assert cond.type == "unobserved"


@pytest.mark.parametrize(
    "raw,op,threshold",
    [
        ("z_score>=2", "ge", 2.0),
        ("z_score>=1", "ge", 1.0),
        ("z_score>=0.5", "ge", 0.5),
        ("z_score<=1", "le", 1.0),
        ("z_score<=2.5", "le", 2.5),
    ],
)
def test_parse_condition_z_score_string(raw: str, op: str, threshold: float) -> None:
    cond = _parse_condition(raw)
    assert cond.type == "z_score"
    assert cond.op == op
    assert cond.threshold == threshold


def test_parse_condition_z_score_dict_full() -> None:
    cond = _parse_condition(
        {"type": "z_score", "op": "ge", "threshold": 2}
    )
    assert cond.type == "z_score"
    assert cond.op == "ge"
    assert cond.threshold == 2.0


def test_parse_condition_z_score_dict_default_op() -> None:
    cond = _parse_condition({"type": "z_score", "threshold": 1.5})
    assert cond.op == "ge"  # default


def test_parse_condition_z_score_string_invalid_op() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition("z_score==2")  # 仅支持 >= / <=


def test_parse_condition_z_score_string_invalid_threshold() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition("z_score>=abc")


def test_parse_condition_unknown_string() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition("not_a_real_condition")


def test_parse_condition_unknown_dict_type() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition({"type": "unknown"})


def test_parse_condition_z_score_dict_missing_threshold() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition({"type": "z_score"})


def test_parse_condition_z_score_dict_invalid_op() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition({"type": "z_score", "op": "==", "threshold": 1})


def test_parse_condition_invalid_root_type() -> None:
    with pytest.raises(PriorityDSLError):
        _parse_condition(123)


# ---------------- Condition.match ----------------


def test_condition_match_bound_violated() -> None:
    cond = _parse_condition("bound_violated")
    assert cond.match(_row(bound_violated=True)) is True
    assert cond.match(_row(bound_violated=False)) is False


def test_condition_match_unobserved() -> None:
    cond = _parse_condition("unobserved")
    assert cond.match(_row(unobserved=True)) is True
    assert cond.match(_row(unobserved=False)) is False


def test_condition_match_z_score_ge_boundary() -> None:
    cond = _parse_condition("z_score>=2")
    assert cond.match(_row(z_score=2.5)) is True
    assert cond.match(_row(z_score=2.0)) is True  # 边界值
    assert cond.match(_row(z_score=1.999)) is False


def test_condition_match_z_score_le_boundary() -> None:
    cond = _parse_condition("z_score<=1")
    assert cond.match(_row(z_score=0.5)) is True
    assert cond.match(_row(z_score=1.0)) is True  # 边界值
    assert cond.match(_row(z_score=1.001)) is False


def test_condition_match_z_score_handles_none() -> None:
    """z_score=None → safe_abs=0 → 不命中 z>=1 / z>=2。"""

    cond_ge1 = _parse_condition("z_score>=1")
    cond_ge2 = _parse_condition("z_score>=2")
    cond_le0 = _parse_condition("z_score<=0")
    assert cond_ge1.match(_row(z_score=None)) is False
    assert cond_ge2.match(_row(z_score=None)) is False
    assert cond_le0.match(_row(z_score=None)) is True


def test_condition_match_z_score_handles_nan() -> None:
    cond = _parse_condition("z_score>=1")
    assert cond.match(_row(z_score=float("nan"))) is False


# ---------------- load_rules_from_dict（合法路径） ----------------


def test_load_rules_from_dict_basic() -> None:
    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "z_ge_2", "condition": "z_score>=2", "level": "high"},
                {"name": "z_ge_1", "condition": "z_score>=1", "level": "med"},
            ]
        }
    )
    assert len(rules) == 2
    assert rules[0].name == "z_ge_2"
    assert rules[0].level == "high"
    assert rules[0].condition.threshold == 2.0
    assert rules[1].condition.threshold == 1.0
    assert rules[1].level == "med"


def test_load_rules_from_dict_full_default() -> None:
    rules = _default_rules_via_dict()
    assert len(rules) == 4
    names = [r.name for r in rules]
    assert names == [
        "bound_violated_force_high",
        "z_score_ge_2",
        "z_score_ge_1",
        "unobserved_downgrade",
    ]
    # bound 规则无 op/threshold
    assert rules[0].condition.type == "bound_violated"
    assert rules[0].condition.op is None
    # z_score 规则有 threshold
    assert rules[1].condition.type == "z_score"
    assert rules[1].condition.op == "ge"
    assert rules[1].condition.threshold == 2.0
    assert rules[3].condition.type == "unobserved"


def test_load_rules_from_dict_with_dict_condition() -> None:
    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "x", "condition": {
                    "type": "z_score", "op": "le", "threshold": 1.5
                }, "level": "low"},
            ]
        }
    )
    assert rules[0].condition.op == "le"
    assert rules[0].condition.threshold == 1.5


# ---------------- load_rules_from_dict（非法路径） ----------------


@pytest.mark.parametrize(
    "bad_data,reason",
    [
        ({}, "missing rules"),
        ({"rules": "not a list"}, "rules must be list"),
        ({"rules": []}, "empty rules"),
        ({"rules": [{"condition": "z_score>=1", "level": "high"}]},
         "missing name"),
        ({"rules": [{"name": "x", "level": "high"}]},
         "missing condition"),
        ({"rules": [{"name": "x", "condition": "z_score>=1", "level": "extreme"}]},
         "invalid level"),
        ({"rules": [{"name": "", "condition": "z_score>=1", "level": "high"}]},
         "empty name"),
        ({"rules": [{"name": "x", "condition": "z_score>=1", "level": "HIGH"}]},
         "uppercase level"),
        ({"rules": [{"name": "x", "condition": 42, "level": "high"}]},
         "bad condition type"),
        ({"rules": ["not a dict"]}, "rule not dict"),
    ],
)
def test_load_rules_from_dict_invalid(bad_data: dict, reason: str) -> None:
    with pytest.raises(PriorityDSLError):
        load_rules_from_dict(bad_data)


def test_load_rules_from_dict_invalid_root_type() -> None:
    with pytest.raises(PriorityDSLError):
        load_rules_from_dict([])  # type: ignore[arg-type]


# ---------------- load_rules（文件路径） ----------------


def test_load_rules_default_yaml_exists_and_parses() -> None:
    """config/priority_rules.yaml 存在且能解析出 4 条默认规则。"""

    path = _default_yaml_path()
    assert path.exists(), f"default YAML 不存在：{path}"
    rules = load_rules(path)
    assert len(rules) == 4
    names = [r.name for r in rules]
    assert "bound_violated_force_high" in names
    assert "z_score_ge_2" in names
    assert "z_score_ge_1" in names
    assert "unobserved_downgrade" in names


def test_load_rules_default_yaml_matches_dict_equivalent() -> None:
    """默认 YAML 内容与 _default_rules_via_dict 等价。"""

    yaml_rules = load_rules(_default_yaml_path())
    dict_rules = _default_rules_via_dict()
    assert len(yaml_rules) == len(dict_rules)
    for y, d in zip(yaml_rules, dict_rules):
        assert y.name == d.name
        assert y.level == d.level
        assert y.condition.type == d.condition.type
        assert y.condition.op == d.condition.op
        assert y.condition.threshold == d.condition.threshold


def test_load_rules_file_not_found() -> None:
    with pytest.raises(PriorityDSLError):
        load_rules("/nonexistent/path/to/priority_rules.yaml")


def test_load_rules_invalid_yaml_syntax(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("rules: [unclosed", encoding="utf-8")
    with pytest.raises(PriorityDSLError):
        load_rules(bad)


def test_load_rules_empty_yaml(tmp_path: Path) -> None:
    bad = tmp_path / "empty.yaml"
    bad.write_text("", encoding="utf-8")
    with pytest.raises(PriorityDSLError):
        load_rules(bad)


def test_load_rules_invalid_yaml_content(tmp_path: Path) -> None:
    """YAML 合法但内容非法（rules 缺字段）。"""

    bad = tmp_path / "bad2.yaml"
    bad.write_text("rules:\n  - condition: z_score>=1\n", encoding="utf-8")
    with pytest.raises(PriorityDSLError):
        load_rules(bad)


# ---------------- apply_rules：默认 4 条规则全场景 ----------------


def test_apply_rules_default_bound_forced_high() -> None:
    """bound 越界 → 强制 high，不受 z_score / unobserved 影响。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=0.5, bound_violated=True), rules) == HIGH
    assert apply_rules(_row(z_score=2.5, bound_violated=True), rules) == HIGH
    # bound + unobserved → 仍强制 high（不降档）
    assert apply_rules(
        _row(z_score=2.5, bound_violated=True, unobserved=True), rules
    ) == HIGH
    # bound + z=None → 仍 high
    assert apply_rules(
        _row(z_score=None, bound_violated=True), rules
    ) == HIGH


def test_apply_rules_default_z_high() -> None:
    """z≥2 + 正常 → high。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=2.5), rules) == HIGH
    assert apply_rules(_row(z_score=2.0), rules) == HIGH  # 边界
    assert apply_rules(_row(z_score=3.5), rules) == HIGH


def test_apply_rules_default_z_high_unobserved_downgrades() -> None:
    """z≥2 + unobserved → high → med（降一档）。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=2.5, unobserved=True), rules) == MED


def test_apply_rules_default_z_med() -> None:
    """1≤z<2 + 正常 → med。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=1.5), rules) == MED
    assert apply_rules(_row(z_score=1.0), rules) == MED  # 边界
    assert apply_rules(_row(z_score=1.999), rules) == MED


def test_apply_rules_default_z_med_unobserved_downgrades() -> None:
    """1≤z<2 + unobserved → med → low。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=1.5, unobserved=True), rules) == LOW


def test_apply_rules_default_z_low() -> None:
    """z<1 + 正常 → low（base 走默认）。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=0.5), rules) == LOW
    assert apply_rules(_row(z_score=0.0), rules) == LOW


def test_apply_rules_default_z_low_unobserved_stays_low() -> None:
    """z<1 + unobserved → low（降档不跌破 low）。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=0.5, unobserved=True), rules) == LOW


def test_apply_rules_default_z_none_is_low() -> None:
    """z=None → safe_abs=0 → 走默认 low。"""

    rules = _default_rules_via_dict()
    assert apply_rules(_row(z_score=None), rules) == LOW


# ---------------- apply_rules：空规则 ----------------


def test_apply_rules_empty_list_returns_low() -> None:
    """空规则列表 → 全部走默认 low。"""

    row = _row(z_score=5.0)
    assert apply_rules(row, []) == LOW


def test_apply_rules_empty_list_with_bound_violated_still_low() -> None:
    """空规则 + bound 越界 → 仍走默认 low（无规则可强制升级）。"""

    row = _row(z_score=5.0, bound_violated=True)
    assert apply_rules(row, []) == LOW


# ---------------- apply_rules：单维规则组合 ----------------


def test_apply_rules_only_z_rules_no_downgrade() -> None:
    """只有 z_score 规则 + 无 unobserved → unobserved 时不降档。"""

    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "z_ge_2", "condition": "z_score>=2", "level": "high"},
                {"name": "z_ge_1", "condition": "z_score>=1", "level": "med"},
            ]
        }
    )
    assert apply_rules(_row(z_score=2.5, unobserved=True), rules) == HIGH
    assert apply_rules(_row(z_score=1.5, unobserved=True), rules) == MED
    assert apply_rules(_row(z_score=0.5, unobserved=True), rules) == LOW


def test_apply_rules_only_bound_rule() -> None:
    """只有 bound_violated 规则 → 其他情况走默认 low。"""

    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "bound", "condition": "bound_violated", "level": "high"},
            ]
        }
    )
    assert apply_rules(_row(bound_violated=True), rules) == HIGH
    assert apply_rules(_row(z_score=2.5), rules) == LOW


def test_apply_rules_first_z_match_wins() -> None:
    """多个 z 规则时首个匹配胜。"""

    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "z_ge_1", "condition": "z_score>=1", "level": "med"},
                {"name": "z_ge_2", "condition": "z_score>=2", "level": "high"},
            ]
        }
    )
    # 顺序：z_ge_1 在前 → z=2.5 命中 z_ge_1 → med
    assert apply_rules(_row(z_score=2.5), rules) == MED


def test_apply_rules_with_z_score_le() -> None:
    """z_score<=N 条件测试。"""

    rules = load_rules_from_dict(
        {
            "rules": [
                {"name": "z_le_1", "condition": "z_score<=1", "level": "low"},
                {"name": "z_ge_2", "condition": "z_score>=2", "level": "high"},
            ]
        }
    )
    assert apply_rules(_row(z_score=0.5), rules) == LOW   # z_le_1 命中
    assert apply_rules(_row(z_score=2.5), rules) == HIGH  # z_ge_2 命中
    # z=1.5 → 两个都不命中 → 默认 low
    assert apply_rules(_row(z_score=1.5), rules) == LOW


# ---------------- apply_rules：与 priority.rank 行为一致性 ----------------


def test_apply_rules_matches_priority_rank() -> None:
    """对一组代表性输入，DSL apply_rules 与 priority.rank 输出应一致。"""

    from field_qc_check.solver.priority import rank as legacy_rank

    rules = _default_rules_via_dict()
    cases = [
        {"z_score": 0.0, "bound_violated": False, "unobserved": False},
        {"z_score": 0.5, "bound_violated": False, "unobserved": False},
        {"z_score": 1.0, "bound_violated": False, "unobserved": False},
        {"z_score": 1.5, "bound_violated": False, "unobserved": False},
        {"z_score": 2.0, "bound_violated": False, "unobserved": False},
        {"z_score": 2.5, "bound_violated": False, "unobserved": False},
        {"z_score": 0.5, "bound_violated": False, "unobserved": True},
        {"z_score": 1.5, "bound_violated": False, "unobserved": True},
        {"z_score": 2.5, "bound_violated": False, "unobserved": True},
        {"z_score": 0.5, "bound_violated": True, "unobserved": False},
        {"z_score": 2.5, "bound_violated": True, "unobserved": True},
        {"z_score": None, "bound_violated": False, "unobserved": False},
    ]
    for case in cases:
        row = _row(**case)
        assert apply_rules(row, rules) == legacy_rank(row), (
            f"不一致：{case}"
        )


# ---------------- apply_rules：默认 YAML 端到端 ----------------


def test_apply_rules_using_default_yaml() -> None:
    """加载默认 YAML 跑 apply_rules，覆盖所有优先级分支。"""

    rules = load_rules(_default_yaml_path())

    assert apply_rules(_row(z_score=2.5, bound_violated=True), rules) == HIGH
    assert apply_rules(_row(z_score=2.5, unobserved=True), rules) == MED
    assert apply_rules(_row(z_score=1.5), rules) == MED
    assert apply_rules(_row(z_score=0.5, unobserved=True), rules) == LOW


# ---------------- Rule / Condition dataclass ----------------


def test_rule_is_frozen() -> None:
    rule = _default_rules_via_dict()[0]
    with pytest.raises(Exception):
        rule.level = LOW  # type: ignore[misc]


def test_condition_is_frozen() -> None:
    cond = _parse_condition("z_score>=1")
    with pytest.raises(Exception):
        cond.threshold = 5.0  # type: ignore[misc]


def test_rule_has_required_fields() -> None:
    rule = _default_rules_via_dict()[1]
    assert hasattr(rule, "name")
    assert hasattr(rule, "condition")
    assert hasattr(rule, "level")
    assert hasattr(rule, "note")
