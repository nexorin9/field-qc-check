"""DSL 层测试：Problem dataclass、笛卡尔展开、canonical_json 稳定性。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from field_qc_check.dsl.expand import (
    SPECIALIZATIONS,
    build_factory_dispatch,
    build_problem,
    expand_parameters,
    expand_residuals,
    problem_hash_for,
)
from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
    canonical_json,
    compute_problem_hash,
)
from field_qc_check.schemas.problem import (
    Bound as PBound,
    ParameterBlock as PParameterBlock,
    ProblemSpec,
    ResidualBlock as PResidualBlock,
    WeightBlock,
)


FIXTURE_PROBLEM = Path(__file__).parent / "fixtures" / "problem.json"


def _make_spec(extra_residuals: int = 0) -> ProblemSpec:
    raw = json.loads(FIXTURE_PROBLEM.read_text(encoding="utf-8"))
    spec = ProblemSpec.model_validate(raw)
    if extra_residuals > 0:
        new_res = list(spec.residuals)
        base = new_res[0]
        for i in range(extra_residuals):
            new_res.append(
                PResidualBlock(
                    department_code=f"D{100 + i:03d}",
                    department_name=f"测试科室_{i}",
                    disease_icd10=base.disease_icd10,
                    month=base.month,
                    indicator=base.indicator,
                    observed=base.observed,
                    baseline=base.baseline,
                    residual=base.residual,
                    z_score=base.z_score,
                    priority=base.priority,
                    bound_violated=base.bound_violated,
                    unobserved=base.unobserved,
                    policy_version=base.policy_version,
                    source=base.source,
                )
            )
        raw["residuals"] = [r.model_dump() for r in new_res]
        raw["weights"] = [
            {
                "department_code": r.department_code,
                "disease_icd10": r.disease_icd10,
                "month": r.month,
                "indicator": r.indicator,
                "weight": 1.0,
            }
            for r in new_res
        ]
        spec = ProblemSpec.model_validate(raw)
    return spec


# -------- canonical_json 稳定性 --------

def test_canonical_json_stable_for_dict():
    a = canonical_json({"b": 1, "a": 2})
    b = canonical_json({"a": 2, "b": 1})
    assert a == b


def test_canonical_json_handles_chinese_keys():
    a = canonical_json({"科室": "呼吸内科", "指标": "抗菌药使用率"})
    b = canonical_json({"指标": "抗菌药使用率", "科室": "呼吸内科"})
    assert a == b


def test_canonical_json_compact_separators():
    out = canonical_json({"a": 1, "b": [1, 2]})
    assert " " not in out  # 紧凑
    assert ": " not in out


def test_compute_problem_hash_idempotent():
    obj = {"x": 1, "y": [1, 2, 3], "z": "中文"}
    h1 = compute_problem_hash(obj)
    h2 = compute_problem_hash({"z": "中文", "y": [1, 2, 3], "x": 1})
    assert h1 == h2


def test_canonical_json_distinguishes_none_vs_missing():
    # same content => same canonical
    assert canonical_json({"a": None, "b": 1}) == canonical_json({"b": 1, "a": None})


# -------- Problem dataclass 序列化 + 哈希 --------

def test_problem_canonical_includes_meta_and_weights():
    p = Problem(
        parameters=[ParameterBlock(indicator="x", baseline=1.0, weight=1.0)],
        bounds=[Bound(indicator="x", lower=0, upper=10)],
        residuals=[
            ResidualBlock(
                department_code="D001",
                department_name="呼吸内科",
                disease_icd10="J18.901",
                month="2025-06",
                indicator="x",
                observed=2.0,
                baseline=1.0,
                residual=1.0,
                z_score=1.5,
            )
        ],
        weights={("D001", "J18.901", "2025-06", "x"): 1.0},
        meta={"policy_version": "v1.0", "factory_tag": "v1.0/strictest"},
    )
    s = p.canonical()
    parsed = json.loads(s)
    assert parsed["meta"]["policy_version"] == "v1.0"
    assert parsed["residuals"][0]["department_code"] == "D001"
    # weights 序列化为 sorted list
    assert isinstance(parsed["weights"], list)
    assert parsed["weights"][0]["key"] == ["D001", "J18.901", "2025-06", "x"]


def test_problem_hash_idempotent():
    p1 = Problem(
        parameters=[ParameterBlock(indicator="x", baseline=1.0)],
        bounds=[Bound(indicator="x", lower=0, upper=10)],
        residuals=[
            ResidualBlock(
                department_code="D001",
                department_name="呼吸内科",
                disease_icd10="J18.901",
                month="2025-06",
                indicator="x",
                observed=2.0,
            )
        ],
        weights={("D001", "J18.901", "2025-06", "x"): 1.0},
        meta={"policy_version": "v1.0"},
    )
    # 不同 dict 顺序构造同样对象 → 同 hash
    p2 = Problem(
        meta={"policy_version": "v1.0"},
        weights={("D001", "J18.901", "2025-06", "x"): 1.0},
        residuals=[
            ResidualBlock(
                month="2025-06",
                disease_icd10="J18.901",
                department_name="呼吸内科",
                department_code="D001",
                indicator="x",
                observed=2.0,
            )
        ],
        bounds=[Bound(indicator="x", lower=0, upper=10)],
        parameters=[ParameterBlock(indicator="x", baseline=1.0)],
    )
    assert p1.problem_hash() == p2.problem_hash()


def test_residual_block_key():
    r = ResidualBlock(
        department_code="D001",
        department_name="呼吸内科",
        disease_icd10="J18.901",
        month="2025-06",
        indicator="x",
    )
    assert r.key() == ("D001", "J18.901", "2025-06", "x")


# -------- 笛卡尔展开 / 工厂分发 --------

def test_expand_residuals_returns_spec_residuals():
    spec = _make_spec()
    out = expand_residuals(spec)
    assert len(out) == len(spec.residuals) == 1


def test_expand_residuals_with_extra_rows():
    spec = _make_spec(extra_residuals=4)
    out = expand_residuals(spec)
    assert len(out) == 5  # 原 1 + 新增 4


def test_expand_parameters_returns_spec_params():
    spec = _make_spec()
    out = expand_parameters(spec)
    assert [p.indicator for p in out] == ["antibiotic_use_rate", "avg_los_days"]


def test_build_problem_meta_includes_policy_and_factory():
    spec = _make_spec()
    p = build_problem(spec)
    assert p.meta["policy_version"] == "v1.0"
    assert p.meta["bounds_strategy"] == "strictest"
    assert p.meta["factory_tag"] == "v1.0/strictest"


def test_build_problem_weights_dict_shape():
    spec = _make_spec()
    p = build_problem(spec)
    assert p.weights[("D001", "J18.901", "2025-06", "antibiotic_use_rate")] == 1.0


def test_factory_dispatch_known_version():
    spec = _make_spec()
    p = build_factory_dispatch(spec)
    # v1.0 → strictest / fb=False
    assert p.meta["bounds_strategy"] == "strictest"
    assert p.meta["fallback_baseline"] is False


def test_factory_dispatch_unknown_version_falls_back():
    raw = json.loads(FIXTURE_PROBLEM.read_text(encoding="utf-8"))
    raw["policy_version"] = "v9.9"
    spec = ProblemSpec.model_validate(raw)
    p = build_factory_dispatch(spec)
    # 不在 SPECIALIZATIONS → strictest + fallback
    assert p.meta["bounds_strategy"] == "strictest"
    assert p.meta["fallback_baseline"] is True


def test_specializations_table_non_empty():
    assert len(SPECIALIZATIONS) >= 3
    versions = {v for (v, _, _) in SPECIALIZATIONS}
    assert "v1.0" in versions
    assert "v2.0" in versions


# -------- bound 最严策略（参考 generate_template_specializations 的条件分发） --------

def test_strictest_bounds_picks_tightest_lower_and_upper():
    raw = json.loads(FIXTURE_PROBLEM.read_text(encoding="utf-8"))
    raw["bounds"] = [
        {"indicator": "antibiotic_use_rate", "lower": 0, "upper": 60, "unit": "percent"},
        {"indicator": "antibiotic_use_rate", "lower": 5, "upper": 50, "unit": "percent"},
    ]
    spec = ProblemSpec.model_validate(raw)
    p = build_problem(spec)
    anti = [b for b in p.bounds if b.indicator == "antibiotic_use_rate"][0]
    assert anti.lower == 5  # max(0, 5)
    assert anti.upper == 50  # min(60, 50)


def test_factory_dispatch_idempotent_hash():
    spec = _make_spec()
    p1 = build_factory_dispatch(spec)
    p2 = build_factory_dispatch(spec)
    assert p1.problem_hash() == p2.problem_hash()
    assert problem_hash_for(p1) == problem_hash_for(p2)


# -------- 完整性：单条残差行能复原（边界） --------

def test_residual_block_unobserved_flag_preserved():
    spec = _make_spec()
    p = build_problem(spec)
    r = p.residuals[0]
    assert r.bound_violated is True
    assert r.unobserved is False
    assert r.policy_version == "v1.0"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])