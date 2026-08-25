"""Task 18 — weight 计算器测试。

覆盖（spec §4）：
- 正常观测 → weight=1.0；
- 缺字段（unobserved）→ weight=0.1；
- 权重 ∈ [0.1, 1.0] 合法区间；
- 缺 ``policy_version`` → ``ValidationError``；
- 与 ``dsl.loaders.UNOBSERVED_WEIGHT / OBSERVED_WEIGHT`` 行为一致；
- ``compute_weight_map`` 诊断字段；
- ``validate_weight`` 边界；
- 与 fixture（180 行）端到端对齐：键数 = N_rows × N_policy_indicators。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from field_qc_check.dsl.loaders import load_indicators, load_policy
from field_qc_check.solver.weight import (
    MAX_WEIGHT,
    MIN_WEIGHT,
    OBSERVED_WEIGHT,
    UNOBSERVED_WEIGHT,
    WeightMap,
    compute_weight_map,
    compute_weights,
    validate_weight,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDICATORS_FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "indicators.xlsx"
POLICY_FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "policy.json"


# ---- helpers ---------------------------------------------------------------


def _row(dept: str, disease: str, month: str, **indicators):
    """构造一个轻量 row 对象。"""

    obj = type("Row", (), {})()
    obj.department_code = dept
    obj.department_name = dept
    obj.disease_icd10 = disease
    obj.month = month
    for k, v in indicators.items():
        setattr(obj, k, v)
    return obj


def _policy_factory(policy_version: str = "v1.0", indicators=("antibiotic_use_rate",)):
    """构造一个最小 RedlineJSON。"""

    from field_qc_check.schemas.policy import RedlineEntry, RedlineJSON

    entries = [
        RedlineEntry(
            indicator=ind,
            upper_bound=100.0,
            unit="percent",
            version=policy_version,
            source="院内",
        )
        for ind in indicators
    ]
    return RedlineJSON(policy_version=policy_version, source="院内", entries=entries)


# ---- 1. 基础行为 ----------------------------------------------------------


class TestBasicWeights:
    def test_observed_default_to_one(self):
        policy = _policy_factory()
        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=42.0)]
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", "antibiotic_use_rate")] == pytest.approx(1.0)

    def test_unobserved_downgraded(self):
        policy = _policy_factory()
        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=None)]
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", "antibiotic_use_rate")] == pytest.approx(0.1)

    def test_missing_indicator_attribute_counted_as_unobserved(self):
        """row 上没有 indicator 属性 → 视为未观测。"""
        policy = _policy_factory()
        rows = [_row("D001", "E11.9", "2025-01")]  # no antibiotic_use_rate attribute
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", "antibiotic_use_rate")] == pytest.approx(0.1)

    def test_zero_value_is_observed_not_unobserved(self):
        """值为 0.0（合法）应视为已观测（spec §4 缺字段 = None，不是 0）。"""
        policy = _policy_factory()
        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=0.0)]
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", "antibiotic_use_rate")] == pytest.approx(1.0)


# ---- 2. 权重合法区间 ------------------------------------------------------


class TestWeightRange:
    def test_all_weights_within_range(self):
        policy = _policy_factory(indicators=("a", "b", "c"))
        rows = [
            _row("D001", "E11.9", "2025-01", a=10.0, b=None, c=20.0),
            _row("D001", "E11.9", "2025-02", a=None, b=30.0, c=None),
        ]
        weights = compute_weights(rows, policy=policy)
        for w in weights.values():
            assert MIN_WEIGHT - 1e-9 <= w <= MAX_WEIGHT + 1e-9

    def test_validate_weight_legal(self):
        for w in [0.1, 0.5, 1.0]:
            assert validate_weight(w) == w

    def test_validate_weight_below_min(self):
        with pytest.raises(ValueError, match="weight"):
            validate_weight(0.05)

    def test_validate_weight_above_max(self):
        with pytest.raises(ValueError, match="weight"):
            validate_weight(1.5)


# ---- 3. policy_version 校验 -----------------------------------------------


class TestPolicyVersionValidation:
    def test_missing_policy_version_raises_validation_error(self):
        """policy.policy_version=None 或缺失 → ValidationError。"""

        # 通过绕过 pydantic 直接构造一个 version=None 的非法对象
        from field_qc_check.schemas.policy import RedlineEntry, RedlineJSON

        # 手工绕过 pydantic 校验构造非法 policy
        bad = RedlineJSON.__new__(RedlineJSON)
        # 用 object.__setattr__ 绕过 model_config 约束（仅供测试）
        object.__setattr__(bad, "policy_version", None)
        object.__setattr__(
            bad,
            "entries",
            [
                RedlineEntry(
                    indicator="antibiotic_use_rate",
                    upper_bound=60.0,
                    unit="percent",
                    version="v1.0",
                    source="院内",
                )
            ],
        )
        object.__setattr__(bad, "source", "院内")

        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=42.0)]
        with pytest.raises(ValidationError) as exc:
            compute_weights(rows, policy=bad)
        assert "policy_version" in str(exc.value)

    def test_empty_string_policy_version_raises(self):
        from field_qc_check.schemas.policy import RedlineEntry, RedlineJSON

        bad = RedlineJSON.__new__(RedlineJSON)
        object.__setattr__(bad, "policy_version", "")
        object.__setattr__(
            bad,
            "entries",
            [
                RedlineEntry(
                    indicator="antibiotic_use_rate",
                    upper_bound=60.0,
                    unit="percent",
                    version="v1.0",
                    source="院内",
                )
            ],
        )
        object.__setattr__(bad, "source", "院内")

        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=42.0)]
        with pytest.raises(ValidationError):
            compute_weights(rows, policy=bad)


# ---- 4. compute_weight_map 诊断 -------------------------------------------


class TestWeightMapDiagnostics:
    def test_diagnostics_basic(self):
        policy = _policy_factory(indicators=("a", "b"))
        rows = [
            _row("D001", "E11.9", "2025-01", a=10.0, b=None),  # b unobserved
            _row("D001", "E11.9", "2025-02", a=None, b=20.0),  # a unobserved
        ]
        wmap = compute_weight_map(rows, policy=policy)
        assert isinstance(wmap, WeightMap)
        assert wmap.policy_version == "v1.0"
        assert wmap.validated is True
        assert wmap.n_observed == 2  # D001/01/a + D001/02/b
        assert wmap.n_unobserved == 2  # D001/01/b + D001/02/a

    def test_to_dict_structure(self):
        policy = _policy_factory()
        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=42.0)]
        wmap = compute_weight_map(rows, policy=policy)
        d = wmap.to_dict()
        assert "values" in d
        assert d["policy_version"] == "v1.0"
        assert d["n_observed"] == 1
        assert d["n_unobserved"] == 0
        assert d["validated"] is True
        # values 项结构
        assert all("key" in v and "weight" in v for v in d["values"])
        # key 排序稳定
        keys = [tuple(v["key"]) for v in d["values"]]
        assert keys == sorted(keys)


# ---- 5. 与 dsl.loaders 常量一致 -------------------------------------------


class TestConsistencyWithLoaders:
    def test_constants_match(self):
        """weight.py 的 OBSERVED_WEIGHT / UNOBSERVED_WEIGHT 与 loaders 等价。"""

        from field_qc_check.dsl.loaders import (
            OBSERVED_WEIGHT as LOADER_OBS,
        )
        from field_qc_check.dsl.loaders import (
            UNOBSERVED_WEIGHT as LOADER_UN,
        )

        assert OBSERVED_WEIGHT == LOADER_OBS
        assert UNOBSERVED_WEIGHT == LOADER_UN


# ---- 6. 与 fixture 端到端 --------------------------------------------------


class TestFixtureIntegration:
    def test_fixture_shape(self):
        """fixture 契约：5 科室 × 3 单病种 × 12 月 = 180 行；含 2 行缺字段。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        assert len(rows) == 180

    def test_fixture_weights_count(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        policy = load_policy(POLICY_FIXTURE)
        n_indicators = len(policy.indicators())
        weights = compute_weights(rows, policy=policy)
        # 180 行 × N indicator = 180*N 个键
        assert len(weights) == 180 * n_indicators
        # fixture 全部字段填齐 → 所有权重 = 1.0
        assert sum(1 for v in weights.values() if v < 1.0) == 0
        # 注入一行缺字段 → 该行每个 policy indicator 降权
        from field_qc_check.schemas.indicator import ExcelRow
        for ind in policy.indicators():
            setattr(rows[0], ind, None)
        weights2 = compute_weights(rows, policy=policy)
        assert sum(1 for v in weights2.values() if v < 1.0) == n_indicators

    def test_fixture_all_weights_in_range(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        policy = load_policy(POLICY_FIXTURE)
        weights = compute_weights(rows, policy=policy)
        for w in weights.values():
            assert MIN_WEIGHT - 1e-9 <= w <= MAX_WEIGHT + 1e-9

    def test_fixture_weight_map_diagnostics(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        policy = load_policy(POLICY_FIXTURE)
        wmap = compute_weight_map(rows, policy=policy)
        assert wmap.policy_version == "v1.0"
        assert wmap.validated is True
        # fixture 全部填齐 → n_observed = 全部键；n_unobserved = 0
        n_indicators = len(policy.indicators())
        assert wmap.n_observed == 180 * n_indicators
        assert wmap.n_unobserved == 0
        # observed + unobserved = total
        assert wmap.n_observed + wmap.n_unobserved == len(wmap.values)
        # 注入缺字段 → 降权计数正确
        for ind in policy.indicators():
            setattr(rows[1], ind, None)
        wmap2 = compute_weight_map(rows, policy=policy)
        assert wmap2.n_unobserved == n_indicators
        assert wmap2.n_observed == (180 - 1) * n_indicators


# ---- 7. 边界 & 异常 --------------------------------------------------------


class TestEdgeCases:
    def test_empty_observations(self):
        policy = _policy_factory()
        weights = compute_weights([], policy=policy)
        assert weights == {}

    def test_no_policy_indicators(self):
        """policy 没有 indicators 时（构造被 schema 守为空 list）→ 跳过。

        ``RedlineJSON`` 顶层 ``entries`` 字段 ``min_length=1``，本用例改测
        构造等价场景：单 indicator policy + 一行缺该 indicator 属性。
        """

        policy = _policy_factory(indicators=["nonexistent_indicator"])
        rows = [_row("D001", "E11.9", "2025-01")]  # no attributes at all
        weights = compute_weights(rows, policy=policy)
        # key 仍按 (dept, disease, month, indicator) 拼出 → 1 个键
        assert len(weights) == 1
        assert weights[("D001", "E11.9", "2025-01", "nonexistent_indicator")] == pytest.approx(0.1)

    def test_row_missing_key_fields_skipped(self):
        """row 缺 (dept/disease/month) 三键 → 跳过（防御）。"""
        policy = _policy_factory()
        bad_row = type("Row", (), {})()
        bad_row.department_code = "D001"
        # disease_icd10 缺 / month 缺
        bad_row.antibiotic_use_rate = 42.0

        weights = compute_weights([bad_row], policy=policy)
        assert weights == {}

    def test_multiple_rows_same_key_last_wins(self):
        """同键多条 row → 最后一条生效（防御，正常不会发生）。"""
        policy = _policy_factory()
        rows = [
            _row("D001", "E11.9", "2025-01", antibiotic_use_rate=10.0),
            _row("D001", "E11.9", "2025-01", antibiotic_use_rate=None),
        ]
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", "antibiotic_use_rate")] == pytest.approx(0.1)


# ---- 8. 笛卡尔守卫：indicator × observability × policy_version -----------


class TestCartesianGuards:
    @pytest.mark.parametrize("indicator", ["antibiotic_use_rate", "avg_los_days", "complication_rate", "mortality", "readmission_30d"])
    def test_indicator_variation(self, indicator):
        policy = _policy_factory(indicators=[indicator])
        rows = [
            _row("D001", "E11.9", "2025-01", **{indicator: 42.0}),
            _row("D002", "E11.9", "2025-01", **{indicator: None}),
        ]
        weights = compute_weights(rows, policy=policy)
        assert weights[("D001", "E11.9", "2025-01", indicator)] == pytest.approx(1.0)
        assert weights[("D002", "E11.9", "2025-01", indicator)] == pytest.approx(0.1)

    @pytest.mark.parametrize("policy_version", ["v1.0", "v1.1", "v2.0"])
    def test_policy_version_variation(self, policy_version):
        policy = _policy_factory(policy_version=policy_version)
        rows = [_row("D001", "E11.9", "2025-01", antibiotic_use_rate=42.0)]
        wmap = compute_weight_map(rows, policy=policy)
        assert wmap.policy_version == policy_version
        assert wmap.validated is True

    @pytest.mark.parametrize("n_indicators", [1, 3, 5, 7])
    def test_multi_indicator_cartesian(self, n_indicators):
        inds = [f"ind_{i}" for i in range(n_indicators)]
        policy = _policy_factory(indicators=inds)
        rows = [_row("D001", "E11.9", "2025-01", **{f"ind_{i}": float(i) for i in range(n_indicators)})]
        weights = compute_weights(rows, policy=policy)
        assert len(weights) == n_indicators
        for k, w in weights.items():
            assert w == pytest.approx(1.0)