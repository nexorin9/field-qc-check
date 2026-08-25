"""utils/canonical + utils/hash 单元测试。

覆盖：

- canonical_json 键顺序无关（dict / 嵌套 dict）；
- canonical_json Unicode 稳定（中文 key / value 不被 escape）；
- canonical_json 紧凑分隔（无空格、无 ``": "``）；
- canonical_json None 与缺字段区分（None 保留为 ``null``，缺字段不出现）；
- canonical_json dataclass / 类对象归一；
- canonical_json set / tuple 稳定（tuple → list，set → 排序 list）；
- compute_problem_hash 幂等（键顺序、unicode 等无关）；
- compute_hash 接受 str 输入；非法类型抛 TypeError；
- 旧入口 ``dsl.problem.canonical_json`` / ``ledger.hash.canonical_json`` 与
  新 ``utils.canonical.canonical_json`` 输出完全一致（向后兼容）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from field_qc_check.utils.canonical import canonical_json, _for_hash
from field_qc_check.utils.hash import compute_hash, compute_problem_hash
from field_qc_check.dsl.problem import (
    canonical_json as dsl_canonical_json,
    compute_problem_hash as dsl_compute_problem_hash,
)
from field_qc_check.ledger.hash import (
    canonical_json as ledger_canonical_json,
    compute_problem_hash as ledger_compute_problem_hash,
)


# ---------------- canonical_json: 键顺序 ----------------


def test_canonical_json_dict_key_order_irrelevant():
    a = canonical_json({"b": 1, "a": 2, "c": 3})
    b = canonical_json({"c": 3, "a": 2, "b": 1})
    assert a == b == '{"a":2,"b":1,"c":3}'


def test_canonical_json_nested_dict_key_order_irrelevant():
    a = canonical_json({"x": {"y": 1, "z": 2}, "k": [1, 2]})
    b = canonical_json({"k": [1, 2], "x": {"z": 2, "y": 1}})
    assert a == b


# ---------------- canonical_json: Unicode ----------------


def test_canonical_json_chinese_keys_preserved():
    out = canonical_json({"科室": "呼吸内科", "指标": "抗菌药使用率"})
    assert out == '{"指标":"抗菌药使用率","科室":"呼吸内科"}'


def test_canonical_json_chinese_values_not_escaped():
    out = canonical_json({"name": "抗菌药使用率"})
    # 不出现 \uXXXX 转义
    assert "\\u" not in out
    assert "抗菌药使用率" in out


def test_canonical_json_handles_mixed_chinese_english():
    obj = {"dept": "呼吸内科", "metric": "antibiotic_use_rate", "value": 60.5}
    a = canonical_json(obj)
    b = canonical_json({"value": 60.5, "metric": "antibiotic_use_rate", "dept": "呼吸内科"})
    assert a == b


# ---------------- canonical_json: 紧凑分隔 ----------------


def test_canonical_json_compact_no_spaces():
    out = canonical_json({"a": 1, "b": [1, 2, 3], "c": {"x": "y"}})
    assert " " not in out
    assert ": " not in out
    # 没有缩进 / 换行
    assert "\n" not in out


def test_canonical_json_list_preserves_order():
    out = canonical_json([3, 1, 2])
    assert out == "[3,1,2]"  # list 保序，不排序


# ---------------- canonical_json: None vs 缺字段 ----------------


def test_canonical_json_none_serialized_as_null():
    out = canonical_json({"a": None, "b": 1})
    assert '"a":null' in out
    assert '"b":1' in out


def test_canonical_json_missing_key_not_serialized():
    # 缺字段（dict 没有该 key）不出现；None 字段仍出现为 null
    a = canonical_json({"a": None})
    b = canonical_json({"a": None, "b": 1})
    # a 不含 "b" 字段；b 含 "b":1
    assert "b" not in a
    assert '"b":1' in b


def test_canonical_json_distinguishes_none_vs_zero():
    assert canonical_json({"x": None}) != canonical_json({"x": 0})
    assert canonical_json({"x": None}) != canonical_json({"x": ""})


# ---------------- canonical_json: dataclass / 对象 ----------------


@dataclass
class _SampleDC:
    name: str
    value: int = 0


def test_canonical_json_handles_dataclass_via_dict():
    out = canonical_json(_SampleDC(name="alpha", value=7))
    assert '"name":"alpha"' in out
    assert '"value":7' in out


@dataclass
class _NestedDC:
    label: str
    inner: _SampleDC = field(default_factory=lambda: _SampleDC(name="x", value=0))


def test_canonical_json_handles_nested_dataclass():
    out = canonical_json(_NestedDC(label="L", inner=_SampleDC(name="y", value=3)))
    assert '"label":"L"' in out
    assert '"name":"y"' in out
    assert '"value":3' in out


class _Plain:
    def __init__(self):
        self.public_attr = "P"
        self._private = "skip"


def test_canonical_json_handles_plain_object_via_dunder_dict():
    out = canonical_json(_Plain())
    assert '"public_attr":"P"' in out
    # 私有属性不出现
    assert "_private" not in out
    assert "skip" not in out


def test_canonical_json_handles_object_with_to_dict():
    class _WithToDict:
        def __init__(self):
            self._internal = "hidden"
            self.visible = "shown"

        def to_dict(self):
            return {"visible": self.visible}

    out = canonical_json(_WithToDict())
    assert '"visible":"shown"' in out
    assert "hidden" not in out


# ---------------- canonical_json: set / tuple ----------------


def test_canonical_json_tuple_becomes_list():
    out = canonical_json((1, 2, 3))
    assert out == "[1,2,3]"


def test_canonical_json_set_sorted_for_determinism():
    a = canonical_json({"v": {3, 1, 2}})
    b = canonical_json({"v": {1, 2, 3}})
    # 集合应排序为 [1,2,3]，与 dict key 排序结合
    assert a == b == '{"v":[1,2,3]}'


def test_canonical_json_frozenset_sorted_for_determinism():
    a = canonical_json([frozenset({"b", "a"})])
    assert a == '[["a","b"]]'


# ---------------- canonical_json: 容错 ----------------


def test_canonical_json_unserializable_object_falls_back_to_str():
    class _Custom:
        def __str__(self):
            return "CUSTOM_REPR"

    out = canonical_json({"k": _Custom()})
    # 归一走 _for_hash 时已降级为 str；最终 JSON 中是其 repr
    assert "CUSTOM_REPR" in out


def test_canonical_json_to_dict_exception_falls_back_to_dict():
    class _BadToDict:
        def to_dict(self):
            raise RuntimeError("nope")

        def __init__(self):
            self.kept = "k"

    out = canonical_json(_BadToDict())
    # _BadToDict.to_dict 抛错 → 走 __dict__ 路径，保留 kept="k"
    assert '"kept":"k"' in out


# ---------------- compute_hash ----------------


def test_compute_hash_known_sha256():
    # sha256("") 空字符串
    assert compute_hash("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    # sha256("abc")
    assert compute_hash("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_compute_hash_deterministic_for_same_input():
    a = compute_hash('{"a":1}')
    b = compute_hash('{"a":1}')
    assert a == b


def test_compute_hash_different_input_different_output():
    a = compute_hash('{"a":1}')
    b = compute_hash('{"a":2}')
    assert a != b


def test_compute_hash_rejects_non_string():
    with pytest.raises(TypeError):
        compute_hash(123)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        compute_hash(None)  # type: ignore[arg-type]


# ---------------- compute_problem_hash: 幂等 ----------------


def test_compute_problem_hash_idempotent_dict():
    obj = {"x": 1, "y": [1, 2, 3], "z": "中文"}
    h1 = compute_problem_hash(obj)
    h2 = compute_problem_hash({"z": "中文", "y": [1, 2, 3], "x": 1})
    assert h1 == h2


def test_compute_problem_hash_idempotent_dataclass():
    a = _SampleDC(name="alpha", value=7)
    b = _SampleDC(name="alpha", value=7)
    assert compute_problem_hash(a) == compute_problem_hash(b)


def test_compute_problem_hash_idempotent_nested_dataclass():
    a = _NestedDC(label="L", inner=_SampleDC(name="y", value=3))
    b = _NestedDC(label="L", inner=_SampleDC(name="y", value=3))
    assert compute_problem_hash(a) == compute_problem_hash(b)


def test_compute_problem_hash_key_order_irrelevant_deep():
    obj1 = {"a": 1, "nested": {"x": 1, "y": 2}}
    obj2 = {"nested": {"y": 2, "x": 1}, "a": 1}
    assert compute_problem_hash(obj1) == compute_problem_hash(obj2)


def test_compute_problem_hash_unicode_stable():
    obj1 = {"name": "抗菌药使用率"}
    obj2 = {"name": "抗菌药使用率"}
    assert compute_problem_hash(obj1) == compute_problem_hash(obj2)


def test_compute_problem_hash_distinguishes_value_change():
    a = {"x": 1}
    b = {"x": 2}
    assert compute_problem_hash(a) != compute_problem_hash(b)


def test_compute_problem_hash_distinguishes_none_vs_missing():
    # None 字段出现为 null；缺字段不出现；二者 hash 不同
    a = compute_problem_hash({"x": None, "y": 1})
    b = compute_problem_hash({"y": 1})  # 缺 x 字段
    assert a != b


# ---------------- 向后兼容：旧入口与新入口等价 ----------------


def test_dsl_problem_canonical_matches_utils_canonical():
    obj = {"b": 1, "a": 2}
    assert dsl_canonical_json(obj) == canonical_json(obj) == ledger_canonical_json(obj)


def test_dsl_problem_compute_hash_matches_utils():
    obj = {"b": 1, "a": 2}
    assert dsl_compute_problem_hash(obj) == compute_problem_hash(obj) == ledger_compute_problem_hash(obj)


def test_legacy_entry_consistent_across_dsl_ledger():
    obj = {"a": [1, 2], "b": {"x": 1}}
    assert (
        dsl_canonical_json(obj)
        == ledger_canonical_json(obj)
        == canonical_json(obj)
    )
    assert (
        dsl_compute_problem_hash(obj)
        == ledger_compute_problem_hash(obj)
        == compute_problem_hash(obj)
    )


# ---------------- _for_hash 单元 ----------------


def test_for_hash_dict_recursive():
    out = _for_hash({"b": 2, "a": {"y": 1, "x": 2}})
    assert out == {"a": {"x": 2, "y": 1}, "b": 2}


def test_for_hash_dict_keys_stringified():
    # 非 str key 应转为 str（避免 JSON dump 抛 TypeError）
    out = _for_hash({1: "a", 2: "b"})
    assert out == {"1": "a", "2": "b"}


def test_for_hash_none_bool_passthrough():
    assert _for_hash(None) is None
    assert _for_hash(True) is True
    assert _for_hash(False) is False
    assert _for_hash(0) == 0
    assert _for_hash("x") == "x"


def test_for_hash_set_sorted():
    assert _for_hash({3, 1, 2}) == [1, 2, 3]


def test_for_hash_tuple_to_list():
    assert _for_hash((1, 2, 3)) == [1, 2, 3]


# ---------------- 端到端：与 Problem 实例配合 ----------------


def test_problem_instance_hash_stable():
    from field_qc_check.dsl.problem import (
        Bound,
        ParameterBlock,
        Problem,
        ResidualBlock,
    )

    p1 = Problem(
        parameters=[ParameterBlock(indicator="antibiotic_use_rate", baseline=50.0, weight=1.0)],
        bounds=[Bound(indicator="antibiotic_use_rate", lower=None, upper=60, unit="percent")],
        residuals=[
            ResidualBlock(
                department_code="D001",
                department_name="呼吸内科",
                disease_icd10="J18.901",
                month="2025-01",
                indicator="antibiotic_use_rate",
                observed=72.5,
                baseline=50.0,
                residual=22.5,
                z_score=2.8,
                priority="high",
                bound_violated=True,
                unobserved=False,
                policy_version="v2.0",
                source="院内制度",
            )
        ],
        weights={("D001", "J18.901", "2025-01", "antibiotic_use_rate"): 1.0},
        meta={"policy_version": "v2.0"},
    )
    # 同实例（不同内存） → 同 hash
    p2 = Problem(
        parameters=[ParameterBlock(indicator="antibiotic_use_rate", baseline=50.0, weight=1.0)],
        bounds=[Bound(indicator="antibiotic_use_rate", lower=None, upper=60, unit="percent")],
        residuals=[
            ResidualBlock(
                department_code="D001",
                department_name="呼吸内科",
                disease_icd10="J18.901",
                month="2025-01",
                indicator="antibiotic_use_rate",
                observed=72.5,
                baseline=50.0,
                residual=22.5,
                z_score=2.8,
                priority="high",
                bound_violated=True,
                unobserved=False,
                policy_version="v2.0",
                source="院内制度",
            )
        ],
        weights={("D001", "J18.901", "2025-01", "antibiotic_use_rate"): 1.0},
        meta={"policy_version": "v2.0"},
    )
    assert p1.problem_hash() == p2.problem_hash()
    assert compute_problem_hash(p1) == compute_problem_hash(p2)


def test_problem_hash_changes_with_value():
    from field_qc_check.dsl.problem import (
        Bound,
        ParameterBlock,
        Problem,
        ResidualBlock,
    )

    def _build(observed: float):
        return Problem(
            parameters=[ParameterBlock(indicator="x", baseline=1.0)],
            bounds=[Bound(indicator="x", upper=10)],
            residuals=[
                ResidualBlock(
                    department_code="D1",
                    department_name="科",
                    disease_icd10="I10",
                    month="2025-01",
                    indicator="x",
                    observed=observed,
                    baseline=1.0,
                    residual=observed - 1.0,
                    z_score=0.5,
                    policy_version="v1.0",
                    source="src",
                )
            ],
        )

    assert compute_problem_hash(_build(2.0)) != compute_problem_hash(_build(3.0))
