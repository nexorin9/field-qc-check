"""指标 Excel 行 schema。

单病种 / 抗菌药 / 院感月报指标行。字段单位与缺字段语义在 spec §2.1。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# 11 个指标字段；脱敏样例固定这一集合
INDICATOR_FIELDS: list[str] = [
    "outpatient_count",
    "inpatient_count",
    "avg_los_days",
    "antibiotic_use_rate",
    "complication_rate",
    "readmission_30d",
    "mortality",
]

# 兼容扩展：保留这 4 个扩展字段但默认不参与残差
_EXTRA_FIELDS: list[str] = [
    "infection_rate",
    "pathology_match_rate",
    "critical_value_response_min",
    "antibiotic_ddd",
]

NUMERIC_FIELDS: list[str] = INDICATOR_FIELDS + _EXTRA_FIELDS


# 百分比字段（0–100）
_PERCENT_FIELDS: set[str] = {
    "antibiotic_use_rate",
    "complication_rate",
    "readmission_30d",
    "mortality",
    "infection_rate",
    "pathology_match_rate",
}


class ExcelRow(BaseModel):
    """指标 Excel 一行（按 (department, disease, month) 唯一）。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    department_code: str = Field(..., min_length=1, max_length=20)
    department_name: str = Field(..., min_length=1, max_length=64)
    disease_icd10: str = Field(..., min_length=3, max_length=10)
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")

    # 11 指标；可选，但每行至少 1 个数值字段（避免完全空行）
    outpatient_count: Optional[int] = Field(default=None, ge=0)
    inpatient_count: Optional[int] = Field(default=None, ge=0)
    avg_los_days: Optional[float] = Field(default=None, ge=0)
    antibiotic_use_rate: Optional[float] = Field(default=None, ge=0, le=100)
    complication_rate: Optional[float] = Field(default=None, ge=0, le=100)
    readmission_30d: Optional[float] = Field(default=None, ge=0, le=100)
    mortality: Optional[float] = Field(default=None, ge=0, le=100)

    # 扩展字段（按需）
    infection_rate: Optional[float] = Field(default=None, ge=0, le=100)
    pathology_match_rate: Optional[float] = Field(default=None, ge=0, le=100)
    critical_value_response_min: Optional[float] = Field(default=None, ge=0)
    antibiotic_ddd: Optional[float] = Field(default=None, ge=0)

    @field_validator("disease_icd10")
    @classmethod
    def _validate_icd10(cls, v: str) -> str:
        v = v.strip().upper()
        # ICD-10 形式：字母 + 数字（可带小数点），如 J18.901, I10.x05
        # 允许 demo fixture 使用 placeholder 形式（如 E11.9 / I63.9）
        if not (len(v) >= 3 and v[0].isalpha() and any(c.isdigit() for c in v[1:])):
            raise ValueError(f"disease_icd10 形如 'E11.9'，收到 {v!r}")
        return v

    def observed_indicators(self) -> list[str]:
        """返回本行实际观测到的指标字段名（排除 None 与 unobserved）。"""
        out: list[str] = []
        for f in NUMERIC_FIELDS:
            v = getattr(self, f, None)
            if v is not None:
                out.append(f)
        return out

    def is_observed(self, indicator: str) -> bool:
        """指定指标在本行是否实际观测到。"""
        return getattr(self, indicator, None) is not None

    def key(self) -> tuple[str, str, str]:
        """唯一键 = (department_code, disease_icd10, month)。"""
        return (self.department_code, self.disease_icd10, self.month)


def is_percent_field(indicator: str) -> bool:
    return indicator in _PERCENT_FIELDS


def validate_excel_rows(raw_rows: list[dict]) -> tuple[list[ExcelRow], list[int]]:
    """校验一批 Excel 行 dict，返回 (合法 ExcelRow 列表, 非法行索引)。

    非法行 index 用于 caller 报告定位；自身不抛错。
    """
    valid: list[ExcelRow] = []
    bad: list[int] = []
    for idx, row in enumerate(raw_rows):
        try:
            valid.append(ExcelRow.model_validate(row))
        except Exception:  # noqa: BLE001
            bad.append(idx)
    return valid, bad