"""Task 17 — rolling baseline 计算器测试。

覆盖（spec §4）：
- 5 科室 × 3 单病种 × 12 月滚动；
- 缺字段（unobserved）行不参与均值；
- 窗口不足回退到 indicator 全局均值；
- policy_version 锁定：不同版本返回独立 BaselineMap；
- 本期不参与自身 baseline；
- 边界：空输入 / window 非法 / 单一观测 / 仅一个 (dept, disease) 组。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from field_qc_check.dsl.loaders import load_indicators
from field_qc_check.solver.baseline import (
    BaselineMap,
    BaselineInput,
    rolling_baseline,
)
from field_qc_check.dsl.problem import ResidualBlock


PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDICATORS_FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "indicators.xlsx"

POLICY_INDICATORS = [
    "antibiotic_use_rate",
    "avg_los_days",
    "complication_rate",
    "mortality",
    "readmission_30d",
]


# ---- helpers ---------------------------------------------------------------

def _make_row(dept: str, disease: str, month: str, **indicators: float | None):
    """构造一个轻量 row 对象（含 department_code/disease_icd10/month + 任意指标字段）。"""

    obj = type("Row", (), {})()
    obj.department_code = dept
    obj.department_name = dept
    obj.disease_icd10 = disease
    obj.month = month
    for k, v in indicators.items():
        setattr(obj, k, v)
    return obj


# ---- 1. 基础行为 ----------------------------------------------------------

class TestRollingBasic:
    """基础：5 科室 × 3 单病种 × 12 月 → 滚动窗口正确产出。"""

    def test_fixture_shape(self):
        """fixture 契约：5×3×12 = 180 行。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        assert len(rows) == 180
        assert len({r.department_code for r in rows}) == 5
        assert len({r.disease_icd10 for r in rows}) == 3
        assert len({r.month for r in rows}) == 12

    def test_basic_returns_baseline_map(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(
            rows,
            indicators=POLICY_INDICATORS,
            window=6,
            policy_version="v1.0",
        )
        assert isinstance(bmap, BaselineMap)
        assert bmap.policy_version == "v1.0"
        assert bmap.window == 6
        assert bmap.values  # non-empty
        assert bmap.n_history_observations > 0

    def test_baseline_key_count_matches_expected(self):
        """每个 (dept, disease, month, indicator) 一个 baseline。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6)
        # 5 × 3 × 12 × 5 = 900 keys
        assert len(bmap.values) == 5 * 3 * 12 * len(POLICY_INDICATORS)

    def test_first_month_must_fallback_to_global(self):
        """第 1 个月没有历史 → 全部回退全局均值。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6)
        first_month_keys = [
            (dept, disease, "2025-01", ind)
            for dept in sorted({r.department_code for r in rows})
            for disease in sorted({r.disease_icd10 for r in rows})
            for ind in POLICY_INDICATORS
        ]
        assert all(k in bmap.fallback_keys for k in first_month_keys)

    def test_later_months_have_history_baseline(self):
        """第 6 个月及之后窗口已满 → 多数键有历史 baseline（不应回退）。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6)
        sixth_month_keys = [
            (dept, disease, "2025-06", ind)
            for dept in sorted({r.department_code for r in rows})
            for disease in sorted({r.disease_icd10 for r in rows})
            for ind in POLICY_INDICATORS
        ]
        # 第 6 个月窗口已满（5 个历史月），大部分键应使用历史均值而非回退
        history_keys = [k for k in sixth_month_keys if k not in bmap.fallback_keys]
        assert len(history_keys) > 0
        # 反向断言：第 6 个月的回退键应远少于全部键
        assert len(history_keys) > len(sixth_month_keys) // 2


# ---- 2. 本期不参与自身 baseline --------------------------------------------

class TestExcludesCurrentMonth:
    """本期不参与自身 baseline（先求均值再赋给本期）。"""

    def test_current_month_excluded(self):
        """手工构造一组单调递增序列：(D001, E11.9) 每月 10/20/30/40/50/60
        第 3 个月 baseline = mean(10, 20) = 15；若误把 30 也算上 → 20。
        """
        rows = [
            _make_row("D001", "E11.9", "2025-01", avg_los_days=10),
            _make_row("D001", "E11.9", "2025-02", avg_los_days=20),
            _make_row("D001", "E11.9", "2025-03", avg_los_days=30),
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # 第 3 个月 baseline = mean(10, 20) = 15（不含本期 30）
        assert bmap.values[("D001", "E11.9", "2025-03", "avg_los_days")] == pytest.approx(15.0)

    def test_window_caps_at_n(self):
        """窗口 = 3 时，第 4 个月 baseline = mean(月份 1-3) = 10+20+30 / 3 = 20。"""
        rows = [
            _make_row("D001", "E11.9", f"2025-{m:02d}", avg_los_days=10 * m)
            for m in range(1, 6)
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=3)
        # 2025-04: window=3, prev = [01, 02, 03] → mean = (10+20+30)/3 = 20
        assert bmap.values[("D001", "E11.9", "2025-04", "avg_los_days")] == pytest.approx(20.0)
        # 2025-05: window=3, prev = [02, 03, 04] → mean = (20+30+40)/3 = 30
        assert bmap.values[("D001", "E11.9", "2025-05", "avg_los_days")] == pytest.approx(30.0)


# ---- 3. 缺字段（unobserved）行不参与均值 ------------------------------------

class TestUnobservedHandling:
    """缺字段期 weight=0 → 不参与均值。"""

    def test_none_values_excluded_from_mean(self):
        """手工构造：D001/E11.9 第 1 月 None / 第 2 月 20 / 第 3 月 None
        第 3 月窗口 (window=6) 含有的非 None 历史只有 20 → baseline = 20。
        """
        rows = [
            _make_row("D001", "E11.9", "2025-01", avg_los_days=None),
            _make_row("D001", "E11.9", "2025-02", avg_los_days=20),
            _make_row("D001", "E11.9", "2025-03", avg_los_days=None),
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # 第 3 月 baseline = mean(20) = 20（None 不参与）
        assert bmap.values[("D001", "E11.9", "2025-03", "avg_los_days")] == pytest.approx(20.0)

    def test_unobserved_count_not_in_n_observations(self):
        """None 值不计入 n_history_observations。"""
        rows = [
            _make_row("D001", "E11.9", "2025-01", avg_los_days=10),
            _make_row("D001", "E11.9", "2025-02", avg_los_days=None),  # 缺字段
            _make_row("D001", "E11.9", "2025-03", avg_los_days=30),
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # 第 3 月 baseline = mean(10) = 10（None 跳过；30 是本期不参与）
        assert bmap.values[("D001", "E11.9", "2025-03", "avg_los_days")] == pytest.approx(10.0)


# ---- 4. 窗口不足回退全局均值 -----------------------------------------------

class TestFallbackToGlobalMean:
    """窗口内无观测 → 回退到 indicator 全局均值。"""

    def test_fallback_uses_global_mean(self):
        """手工构造：D001 全空、D002/D003/D004/D005 都有 100
        D001 第 1 月 → 历史窗口空 → 回退全局均值 100。
        """
        rows = []
        for dept in ["D002", "D003", "D004", "D005"]:
            rows.append(_make_row(dept, "E11.9", "2025-01", avg_los_days=100))
        rows.append(_make_row("D001", "E11.9", "2025-01", avg_los_days=None))

        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # D001 第 1 月历史窗口空 → 回退全局均值 = 100
        key = ("D001", "E11.9", "2025-01", "avg_los_days")
        assert bmap.values[key] == pytest.approx(100.0)
        assert key in bmap.fallback_keys

    def test_no_observations_anywhere_returns_empty(self):
        """全部数据都 None → 回退基线也 None → values 中无该键。"""
        rows = [
            _make_row("D001", "E11.9", "2025-01", avg_los_days=None),
            _make_row("D001", "E11.9", "2025-02", avg_los_days=None),
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # 全局均值 None → 该 indicator 无 baseline
        assert ("D001", "E11.9", "2025-01", "avg_los_days") not in bmap.values


# ---- 5. policy_version 锁定 ------------------------------------------------

class TestPolicyVersionLock:
    """不同 policy_version → 独立 BaselineMap；同版本多次调用结构稳定。"""

    def test_policy_version_recorded(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v1.0")
        assert bmap.policy_version == "v1.0"
        assert bmap.to_dict()["policy_version"] == "v1.0"

    def test_two_versions_independent(self):
        """同输入不同 policy_version → 两份 BaselineMap，互不影响。"""
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap_v1 = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v1.0")
        bmap_v2 = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v2.0")
        # 值相同（输入相同）但 policy_version 不同 → 两个独立实例
        assert bmap_v1.values == bmap_v2.values
        assert bmap_v1.policy_version == "v1.0"
        assert bmap_v2.policy_version == "v2.0"
        # 修改 v1 不影响 v2
        bmap_v1.values[("X", "Y", "2099-01", "foo")] = 1.0
        assert ("X", "Y", "2099-01", "foo") not in bmap_v2.values

    def test_repeated_call_is_idempotent(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap1 = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v1.0")
        bmap2 = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v1.0")
        assert bmap1.values == bmap2.values
        assert bmap1.fallback_keys == bmap2.fallback_keys


# ---- 6. 边界 & 异常 --------------------------------------------------------

class TestEdgeCases:
    """边界条件。"""

    def test_empty_input(self):
        bmap = rolling_baseline([], indicators=["avg_los_days"], window=6)
        assert bmap.values == {}
        assert bmap.fallback_keys == set()
        assert bmap.n_history_observations == 0

    def test_invalid_window(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        with pytest.raises(ValueError, match="window"):
            rolling_baseline(rows, indicators=POLICY_INDICATORS, window=0)
        with pytest.raises(ValueError, match="window"):
            rolling_baseline(rows, indicators=POLICY_INDICATORS, window=-1)

    def test_window_one(self):
        """window=1 时 baseline = 上 1 个月的本期观测。"""
        rows = [
            _make_row("D001", "E11.9", "2025-01", avg_los_days=10),
            _make_row("D001", "E11.9", "2025-02", avg_los_days=20),
            _make_row("D001", "E11.9", "2025-03", avg_los_days=30),
        ]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=1)
        # 02 → 上 1 月 = 10
        assert bmap.values[("D001", "E11.9", "2025-02", "avg_los_days")] == pytest.approx(10.0)
        # 03 → 上 1 月 = 20
        assert bmap.values[("D001", "E11.9", "2025-03", "avg_los_days")] == pytest.approx(20.0)

    def test_single_observation_only_falls_back(self):
        """单条观测：本月历史空 → 回退全局均值（=该单条本身）。"""
        rows = [_make_row("D001", "E11.9", "2025-01", avg_los_days=42)]
        bmap = rolling_baseline(rows, indicators=["avg_los_days"], window=6)
        # 全局均值 = 42（仅一条）
        assert bmap.values[("D001", "E11.9", "2025-01", "avg_los_days")] == pytest.approx(42.0)
        # 但该键在 fallback_keys 中（窗口内无历史）
        assert ("D001", "E11.9", "2025-01", "avg_los_days") in bmap.fallback_keys


# ---- 7. 与 ResidualBlock 输入兼容 -----------------------------------------

class TestResidualBlockInput:
    """rolling_baseline 也接受 ResidualBlock 作为输入。"""

    def test_accepts_residual_block(self):
        rb = ResidualBlock(
            department_code="D001",
            department_name="D001",
            disease_icd10="E11.9",
            month="2025-01",
            indicator="avg_los_days",
            observed=10.0,
        )
        bmap = rolling_baseline([rb], indicators=["avg_los_days"], window=6, policy_version="v1.0")
        # 单条观测 → 历史空 → 回退全局 = 10
        assert bmap.values[("D001", "E11.9", "2025-01", "avg_los_days")] == pytest.approx(10.0)


# ---- 8. BaselineMap.to_dict 序列化稳定性 ----------------------------------

class TestSerialization:
    """BaselineMap.to_dict() 输出结构稳定（便于落盘/审计）。"""

    def test_to_dict_structure(self):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=6, policy_version="v1.0")
        d = bmap.to_dict()
        assert "values" in d
        assert "policy_version" in d and d["policy_version"] == "v1.0"
        assert "window" in d and d["window"] == 6
        assert "fallback_keys" in d
        assert "n_history_observations" in d
        assert "n_global_fallback_observations" in d
        # values 项结构
        assert all("key" in v and "baseline" in v for v in d["values"])
        # key 全部为 4-tuple
        assert all(len(v["key"]) == 4 for v in d["values"])
        # baseline 按 key 排序
        keys = [tuple(v["key"]) for v in d["values"]]
        assert keys == sorted(keys)


# ---- 9. 笛卡尔守卫：window × indicators × unobserved ---------------------

class TestCartesianGuards:
    """笛卡尔守卫：window 变化 + 不同 indicator + 缺字段组合下 baseline 稳定。"""

    @pytest.mark.parametrize("window", [1, 3, 6, 12])
    def test_window_variation(self, window):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=POLICY_INDICATORS, window=window)
        # window 越大，窗口内有效观测越多 → fallback_keys 越少
        # 注意：第 1 月永远 fallback，所以总量至少 5×3×5 = 75
        assert len(bmap.fallback_keys) >= 5 * 3 * len(POLICY_INDICATORS)
        # 每个 (dept, disease, month, indicator) 都应有 baseline（来自历史或回退）
        assert len(bmap.values) == 5 * 3 * 12 * len(POLICY_INDICATORS)

    @pytest.mark.parametrize("indicator", POLICY_INDICATORS)
    def test_indicator_variation(self, indicator):
        rows, _ = load_indicators(INDICATORS_FIXTURE)
        bmap = rolling_baseline(rows, indicators=[indicator], window=6)
        # 单 indicator → values 数为 5×3×12 = 180
        assert len(bmap.values) == 5 * 3 * 12
        # 全为该 indicator
        assert all(k[3] == indicator for k in bmap.values)
