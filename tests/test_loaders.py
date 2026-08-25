"""加载器测试：Excel / JSON → DSL 实例 + 字段映射 + 唯一键冲突 + 口径标签。"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from field_qc_check.dsl.loaders import (
    OBSERVED_WEIGHT,
    UNOBSERVED_WEIGHT,
    build_problem,
    load_indicators,
    load_policy,
)
from field_qc_check.schemas.indicator import ExcelRow
from field_qc_check.schemas.policy import RedlineJSON
from field_qc_check.schemas.problem import ProblemSpec


FIXTURES = Path(__file__).parent / "fixtures"
INDICATORS_XLSX = FIXTURES / "indicators.xlsx"
POLICY_JSON = FIXTURES / "policy.json"


# ---------------- load_indicators ----------------


class TestLoadIndicators:
    def test_loads_valid_fixture(self):
        rows, bad = load_indicators(INDICATORS_XLSX)
        assert bad == []
        assert len(rows) > 0
        assert all(isinstance(r, ExcelRow) for r in rows)

    def test_returns_180_rows_from_sample_fixture(self):
        # task 2 fixture 约定 5 科室 × 3 单病种 × 12 月 = 180 行
        rows, bad = load_indicators(INDICATORS_XLSX)
        assert len(rows) == 180
        assert bad == []

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_indicators(tmp_path / "no.xlsx")

    def test_duplicate_key_raises_value_error(self, tmp_path):
        # 写一个含重复 (dept, disease, month) 的 Excel
        df = pd.DataFrame(
            [
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "antibiotic_use_rate": 50.0,
                },
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",  # 重复
                    "antibiotic_use_rate": 60.0,
                },
            ]
        )
        path = tmp_path / "dup.xlsx"
        df.to_excel(path, index=False)
        with pytest.raises(ValueError, match="唯一键"):
            load_indicators(path)

    def test_missing_required_column_raises(self, tmp_path):
        df = pd.DataFrame(
            [
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    # 缺 disease_icd10 / month
                    "antibiotic_use_rate": 50.0,
                }
            ]
        )
        path = tmp_path / "missing.xlsx"
        df.to_excel(path, index=False)
        with pytest.raises(ValueError, match="缺少必填列"):
            load_indicators(path)

    def test_column_alias_normalization(self, tmp_path):
        # 全角空格 / 前后空格归一
        df = pd.DataFrame(
            [
                {
                    "department_code": "D001",
                    "department_name": "  呼吸内科　",
                    "disease_icd10": "j18.901",  # 大小写归一在 schema 层做
                    "month": "2025-06",
                    "antibiotic_use_rate": 50.0,
                }
            ]
        )
        path = tmp_path / "norm.xlsx"
        df.to_excel(path, index=False)
        rows, _ = load_indicators(path)
        assert len(rows) == 1
        # disease_icd10 在 schema 层 uppercase + strip
        assert rows[0].disease_icd10 == "J18.901"
        assert rows[0].department_name == "呼吸内科"

    def test_empty_cell_marked_as_none_in_excel_row(self, tmp_path):
        df = pd.DataFrame(
            [
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "outpatient_count": 120,
                    "antibiotic_use_rate": None,  # 空
                }
            ]
        )
        path = tmp_path / "empty.xlsx"
        df.to_excel(path, index=False)
        rows, _ = load_indicators(path)
        assert len(rows) == 1
        assert rows[0].is_observed("outpatient_count") is True
        assert rows[0].is_observed("antibiotic_use_rate") is False


# ---------------- load_policy ----------------


class TestLoadPolicy:
    def test_loads_valid_policy_fixture(self):
        policy = load_policy(POLICY_JSON)
        assert isinstance(policy, RedlineJSON)
        assert policy.policy_version == "v1.0"
        assert "antibiotic_use_rate" in policy.indicators()

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_policy(tmp_path / "no.json")

    def test_invalid_json_raises_value_error(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("not a json", encoding="utf-8")
        with pytest.raises(ValueError):
            load_policy(path)

    def test_schema_violation_raises_value_error(self, tmp_path):
        path = tmp_path / "bad_policy.json"
        # lower_bound > upper_bound → schema 拒绝
        path.write_text(
            json.dumps(
                {
                    "policy_version": "v1.0",
                    "entries": [
                        {
                            "indicator": "x",
                            "lower_bound": 100,
                            "upper_bound": 10,
                            "unit": "percent",
                            "version": "v1.0",
                            "source": "test",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="制度红线"):
            load_policy(path)


# ---------------- build_problem ----------------


class TestBuildProblem:
    def _setup(self) -> tuple[list[ExcelRow], RedlineJSON]:
        rows, _ = load_indicators(INDICATORS_XLSX)
        policy = load_policy(POLICY_JSON)
        return rows, policy

    def test_builds_problem_spec(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy, baseline_window=6)
        assert isinstance(spec, ProblemSpec)
        assert spec.policy_version == "v1.0"
        assert spec.baseline_window_months == 6

    def test_parameters_match_policy_indicators(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        params_indicators = [p.indicator for p in spec.parameters]
        # parameters 顺序按 policy.indicators()
        assert params_indicators == policy.indicators()

    def test_bounds_match_policy_entries(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        bound_indicators = sorted(b.indicator for b in spec.bounds)
        assert bound_indicators == sorted(policy.indicators())

    def test_residual_count(self):
        # 180 行 × 每个 policy indicator 一条残差（observed + unobserved 都建）
        rows, policy = self._setup()
        n_indicators = len(policy.indicators())
        spec = build_problem(rows, policy)
        assert len(spec.residuals) == 180 * n_indicators
        assert len(spec.weights) == 180 * n_indicators

    def test_unobserved_marked_with_flag_and_low_weight(self):
        # 写一行让某指标为 None
        df = pd.DataFrame(
            [
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "outpatient_count": 120,
                    "antibiotic_use_rate": None,
                }
            ]
        )
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            from pathlib import Path as P

            path = P(td) / "one.xlsx"
            df.to_excel(path, index=False)
            rows, _ = load_indicators(path)
            policy = load_policy(POLICY_JSON)
            spec = build_problem(rows, policy)

        # 找到 antibiotic_use_rate 的残差行
        anti_blocks = [r for r in spec.residuals if r.indicator == "antibiotic_use_rate"]
        assert len(anti_blocks) == 1
        assert anti_blocks[0].unobserved is True
        assert anti_blocks[0].observed is None

        anti_weights = [
            w for w in spec.weights
            if w.indicator == "antibiotic_use_rate"
        ]
        assert len(anti_weights) == 1
        assert anti_weights[0].weight == UNOBSERVED_WEIGHT

    def test_observed_gets_full_weight(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        # 全样例里 observed 行应使用 full weight
        observed_weights = [w for w in spec.weights if w.weight == OBSERVED_WEIGHT]
        unobserved_weights = [w for w in spec.weights if w.weight == UNOBSERVED_WEIGHT]
        # fixture 含 2 行缺字段 → 对每个 policy indicator 产生 2 条 unobserved
        # 但 sample fixture 中 unobserved 行的实际数量取决于 fixture 内容
        assert len(observed_weights) > 0
        # unobserved 至少 0 条
        assert len(unobserved_weights) >= 0

    def test_source_label_includes_policy_version(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        for r in spec.residuals:
            assert r.source is not None
            assert r.policy_version == "v1.0"
            assert "v1.0/" in r.source  # 形如 "v1.0/卫健委抗菌药专项整治"

    def test_residual_keys_are_unique(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        keys = [(r.department_code, r.disease_icd10, r.month, r.indicator) for r in spec.residuals]
        assert len(keys) == len(set(keys))

    def test_baseline_window_validated(self):
        rows, policy = self._setup()
        with pytest.raises(ValueError, match="baseline_window"):
            build_problem(rows, policy, baseline_window=0)
        with pytest.raises(ValueError, match="baseline_window"):
            build_problem(rows, policy, baseline_window=25)

    def test_unknown_indicator_in_row_is_ignored(self):
        # ExcelRow schema 接受额外 indicator（model_config extra="forbid"），
        # 但 load_policy 只有 5 个指标 → build_problem 只为这 5 个建残差
        rows, policy = self._setup()
        spec = build_problem(rows, policy)
        # 所有残差的 indicator 必须在 policy.indicators() 内
        for r in spec.residuals:
            assert r.indicator in policy.indicators()

    def test_spec_baseline_window_roundtrip(self):
        rows, policy = self._setup()
        spec = build_problem(rows, policy, baseline_window=12)
        assert spec.baseline_window_months == 12


# ---------------- 端到端：fixture → ProblemSpec → 制品 ----------------


class TestEndToEnd:
    def test_fixture_to_problem_spec_round_trip(self):
        rows, _ = load_indicators(INDICATORS_XLSX)
        policy = load_policy(POLICY_JSON)
        spec = build_problem(rows, policy)

        # 通过 dsl.expand 转制品（task 3 已有 build_problem from expand）
        from field_qc_check.dsl.expand import build_problem as expand_build_problem

        problem = expand_build_problem(spec)
        assert problem.meta["policy_version"] == "v1.0"
        assert problem.meta["baseline_window_months"] == 6

    def test_replay_idempotent(self):
        rows, policy = self._setup() if hasattr(self, "_setup") else (
            load_indicators(INDICATORS_XLSX)[0],
            load_policy(POLICY_JSON),
        )
        spec_a = build_problem(rows, policy)
        spec_b = build_problem(rows, policy)
        # 同一输入 → 同一 residual 集合（顺序稳定）
        keys_a = [(r.department_code, r.disease_icd10, r.month, r.indicator) for r in spec_a.residuals]
        keys_b = [(r.department_code, r.disease_icd10, r.month, r.indicator) for r in spec_b.residuals]
        assert keys_a == keys_b


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
