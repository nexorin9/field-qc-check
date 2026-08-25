"""三套 schema 的合法/非法 fixture 断言。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from field_qc_check.schemas.indicator import (
    ExcelRow,
    NUMERIC_FIELDS,
    is_percent_field,
    validate_excel_rows,
)
from field_qc_check.schemas.policy import (
    POLICY_UNIT_ENUM,
    RedlineEntry,
    RedlineJSON,
)
from field_qc_check.schemas.problem import (
    Bound,
    ParameterBlock,
    ProblemSpec,
    ResidualBlock,
    WeightBlock,
)


FIXTURES = Path(__file__).parent / "fixtures"


# ---------------- indicator.ExcelRow ----------------


class TestExcelRow:
    def test_valid_full_row(self):
        row = ExcelRow.model_validate(
            {
                "department_code": "D001",
                "department_name": "呼吸内科",
                "disease_icd10": "J18.901",
                "month": "2025-06",
                "outpatient_count": 120,
                "inpatient_count": 30,
                "avg_los_days": 8.5,
                "antibiotic_use_rate": 55.0,
                "complication_rate": 2.5,
                "readmission_30d": 4.0,
                "mortality": 0.8,
            }
        )
        assert row.department_code == "D001"
        assert row.disease_icd10 == "J18.901"
        assert row.key() == ("D001", "J18.901", "2025-06")
        assert "outpatient_count" in row.observed_indicators()

    def test_missing_optional_keeps_row(self):
        row = ExcelRow.model_validate(
            {
                "department_code": "D002",
                "department_name": "心血管内科",
                "disease_icd10": "I63.9",
                "month": "2025-07",
                "outpatient_count": 100,
            }
        )
        assert row.observed_indicators() == ["outpatient_count"]
        assert not row.is_observed("avg_los_days")

    def test_invalid_month_format_rejected(self):
        with pytest.raises(ValidationError):
            ExcelRow.model_validate(
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025/06",
                    "outpatient_count": 1,
                }
            )

    def test_invalid_icd10_rejected(self):
        with pytest.raises(ValidationError):
            ExcelRow.model_validate(
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "123",
                    "month": "2025-06",
                    "outpatient_count": 1,
                }
            )

    def test_extra_field_rejected(self):
        with pytest.raises(ValidationError):
            ExcelRow.model_validate(
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "outpatient_count": 1,
                    "unknown_field": 99,
                }
            )

    def test_negative_outpatient_rejected(self):
        with pytest.raises(ValidationError):
            ExcelRow.model_validate(
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "outpatient_count": -1,
                }
            )

    def test_percent_over_100_rejected(self):
        with pytest.raises(ValidationError):
            ExcelRow.model_validate(
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "antibiotic_use_rate": 105.0,
                }
            )

    def test_icd10_lowercased_to_upper(self):
        row = ExcelRow.model_validate(
            {
                "department_code": "D001",
                "department_name": "呼吸内科",
                "disease_icd10": "j18.901",
                "month": "2025-06",
                "outpatient_count": 1,
            }
        )
        assert row.disease_icd10 == "J18.901"

    def test_is_percent_field_classifier(self):
        assert is_percent_field("antibiotic_use_rate")
        assert is_percent_field("mortality")
        assert not is_percent_field("avg_los_days")
        assert not is_percent_field("outpatient_count")

    def test_validate_excel_rows_returns_bad_indices(self):
        good = {
            "department_code": "D001",
            "department_name": "呼吸内科",
            "disease_icd10": "J18.901",
            "month": "2025-06",
            "outpatient_count": 10,
        }
        bad = {"department_code": "D001", "month": "wrong", "outpatient_count": 1}
        valid, bad_idx = validate_excel_rows([good, bad])
        assert len(valid) == 1
        assert bad_idx == [1]


# ---------------- policy.RedlineEntry / RedlineJSON ----------------


class TestPolicy:
    def test_valid_entry(self):
        e = RedlineEntry.model_validate(
            {
                "indicator": "antibiotic_use_rate",
                "lower_bound": 0,
                "upper_bound": 60,
                "unit": "percent",
                "version": "v1.0",
                "source": "院内",
            }
        )
        assert e.unit == "percent"

    def test_invalid_unit_rejected(self):
        with pytest.raises(ValidationError):
            RedlineEntry.model_validate(
                {
                    "indicator": "x",
                    "upper_bound": 1,
                    "unit": "unknown",
                    "version": "v1.0",
                }
            )

    def test_lower_greater_than_upper_rejected(self):
        with pytest.raises(ValidationError):
            RedlineEntry.model_validate(
                {
                    "indicator": "x",
                    "lower_bound": 10,
                    "upper_bound": 5,
                    "unit": "percent",
                    "version": "v1.0",
                }
            )

    def test_missing_version_rejected(self):
        with pytest.raises(ValidationError):
            RedlineEntry.model_validate(
                {"indicator": "x", "upper_bound": 1, "unit": "percent"}
            )

    def test_missing_both_bounds_rejected(self):
        with pytest.raises(ValidationError):
            RedlineEntry.model_validate(
                {"indicator": "x", "unit": "percent", "version": "v1.0"}
            )

    def test_valid_redline_json(self):
        raw = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
        rj = RedlineJSON.model_validate(raw)
        assert rj.policy_version == "v1.0"
        assert "antibiotic_use_rate" in rj.indicators()
        assert rj.get("antibiotic_use_rate") is not None
        assert rj.get("non_existent") is None

    def test_redline_version_mismatch_rejected(self):
        bad = {
            "policy_version": "v1.0",
            "source": "院内",
            "entries": [
                {
                    "indicator": "antibiotic_use_rate",
                    "upper_bound": 60,
                    "unit": "percent",
                    "version": "v2.0",  # 不一致
                }
            ],
        }
        with pytest.raises(ValidationError):
            RedlineJSON.model_validate(bad)

    def test_redline_duplicate_indicator_rejected(self):
        bad = {
            "policy_version": "v1.0",
            "source": "院内",
            "entries": [
                {
                    "indicator": "antibiotic_use_rate",
                    "upper_bound": 60,
                    "unit": "percent",
                    "version": "v1.0",
                },
                {
                    "indicator": "antibiotic_use_rate",
                    "upper_bound": 50,
                    "unit": "percent",
                    "version": "v1.0",
                },
            ],
        }
        with pytest.raises(ValidationError):
            RedlineJSON.model_validate(bad)

    def test_unit_enum_values(self):
        assert "percent" in POLICY_UNIT_ENUM
        assert "count" in POLICY_UNIT_ENUM
        assert "days" in POLICY_UNIT_ENUM
        assert "per_1000_days" in POLICY_UNIT_ENUM


# ---------------- problem.ProblemSpec ----------------


class TestProblemSpec:
    def test_valid_problem_spec(self):
        spec = ProblemSpec.model_validate(
            {
                "policy_version": "v1.0",
                "baseline_window_months": 6,
                "parameters": [
                    {"indicator": "antibiotic_use_rate", "baseline": 55.0}
                ],
                "bounds": [
                    {
                        "indicator": "antibiotic_use_rate",
                        "lower": 0,
                        "upper": 60,
                        "unit": "percent",
                    }
                ],
                "residuals": [
                    {
                        "department_code": "D001",
                        "department_name": "呼吸内科",
                        "disease_icd10": "J18.901",
                        "month": "2025-06",
                        "indicator": "antibiotic_use_rate",
                        "observed": 72.5,
                        "baseline": 55.0,
                    }
                ],
                "weights": [
                    {
                        "department_code": "D001",
                        "disease_icd10": "J18.901",
                        "month": "2025-06",
                        "indicator": "antibiotic_use_rate",
                        "weight": 1.0,
                    }
                ],
            }
        )
        assert spec.policy_version == "v1.0"
        assert len(spec.bounds_for("antibiotic_use_rate")) == 1
        assert spec.bounds_for("non_existent") == []

    def test_residual_key_duplicate_rejected(self):
        bad = {
            "policy_version": "v1.0",
            "parameters": [],
            "bounds": [],
            "residuals": [
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "indicator": "a",
                    "observed": 1,
                },
                {
                    "department_code": "D001",
                    "department_name": "呼吸内科",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "indicator": "a",
                    "observed": 1,
                },
            ],
            "weights": [],
        }
        with pytest.raises(ValidationError):
            ProblemSpec.model_validate(bad)

    def test_bound_validation_in_problem_spec(self):
        with pytest.raises(ValidationError):
            Bound.model_validate({"indicator": "x", "lower": 10, "upper": 5})

    def test_problem_spec_from_fixture(self):
        raw = json.loads((FIXTURES / "problem.json").read_text(encoding="utf-8"))
        spec = ProblemSpec.model_validate(raw)
        assert spec.residual_keys() == [("D001", "J18.901", "2025-06", "antibiotic_use_rate")]

    def test_residual_block_key(self):
        rb = ResidualBlock.model_validate(
            {
                "department_code": "D001",
                "department_name": "呼吸内科",
                "disease_icd10": "J18.901",
                "month": "2025-06",
                "indicator": "antibiotic_use_rate",
                "observed": 70.0,
            }
        )
        assert rb.key() == ("D001", "J18.901", "2025-06", "antibiotic_use_rate")

    def test_parameter_block_default_weight(self):
        pb = ParameterBlock.model_validate({"indicator": "x", "baseline": 1.0})
        assert pb.weight == 1.0

    def test_weight_block_range(self):
        # 合法边界
        WeightBlock.model_validate(
            {
                "department_code": "D001",
                "disease_icd10": "J18.901",
                "month": "2025-06",
                "indicator": "x",
                "weight": 0.0,
            }
        )
        WeightBlock.model_validate(
            {
                "department_code": "D001",
                "disease_icd10": "J18.901",
                "month": "2025-06",
                "indicator": "x",
                "weight": 10.0,
            }
        )
        # 越界
        with pytest.raises(ValidationError):
            WeightBlock.model_validate(
                {
                    "department_code": "D001",
                    "disease_icd10": "J18.901",
                    "month": "2025-06",
                    "indicator": "x",
                    "weight": 11.0,
                }
            )

    def test_to_dict_round_trip(self):
        raw = json.loads((FIXTURES / "problem.json").read_text(encoding="utf-8"))
        spec = ProblemSpec.model_validate(raw)
        # 应能 round-trip
        spec2 = ProblemSpec.model_validate(spec.to_dict())
        assert spec2.policy_version == spec.policy_version
        assert len(spec2.residuals) == len(spec.residuals)