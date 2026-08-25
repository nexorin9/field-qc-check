"""Problem DSL schema。

声明式四块结构：parameters / bounds / residuals / weights。
残差块键 = (department_code, disease_icd10, month)。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


ResidualKey = tuple[str, str, str, str]  # (department_code, disease_icd10, month, indicator)


class ParameterBlock(BaseModel):
    """一组参数（按指标维度）。"""

    model_config = ConfigDict(extra="forbid")

    indicator: str = Field(..., min_length=1)
    baseline: Optional[float] = Field(default=None)
    weight: float = Field(default=1.0, ge=0.0, le=10.0)


class ResidualBlock(BaseModel):
    """一条残差记录：某 (科室, 单病种, 月) 上某指标的偏差。"""

    model_config = ConfigDict(extra="forbid")

    department_code: str = Field(..., min_length=1)
    department_name: str = Field(..., min_length=1)
    disease_icd10: str = Field(..., min_length=3, max_length=10)
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    indicator: str = Field(..., min_length=1)
    observed: Optional[float] = None
    baseline: Optional[float] = None
    residual: Optional[float] = None
    z_score: Optional[float] = None
    priority: Optional[str] = None  # high/med/low — 由 solver 填
    bound_violated: bool = False
    unobserved: bool = False
    policy_version: Optional[str] = None
    source: Optional[str] = None

    def key(self) -> ResidualKey:
        return (self.department_code, self.disease_icd10, self.month, self.indicator)


class Bound(BaseModel):
    """一条 bound（与 RedlineEntry 对应，但运行时不依赖政策文件）。"""

    model_config = ConfigDict(extra="forbid")

    indicator: str = Field(..., min_length=1)
    lower: Optional[float] = None
    upper: Optional[float] = None
    unit: str = Field(default="count", max_length=16)

    @model_validator(mode="after")
    def _validate(self) -> "Bound":
        if self.lower is None and self.upper is None:
            raise ValueError("lower / upper 至少填一个")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError(f"lower({self.lower}) > upper({self.upper})")
        return self


class WeightBlock(BaseModel):
    """一行残差的可信度权重。"""

    model_config = ConfigDict(extra="forbid")

    department_code: str
    disease_icd10: str
    month: str
    indicator: str
    weight: float = Field(default=1.0, ge=0.0, le=10.0)


class ProblemSpec(BaseModel):
    """声明式 Problem 顶层 DSL。"""

    model_config = ConfigDict(extra="forbid")

    policy_version: str = Field(..., pattern=r"^v\d+(\.\d+){1,2}$")
    baseline_window_months: int = Field(default=6, ge=1, le=24)
    parameters: list[ParameterBlock] = Field(default_factory=list)
    bounds: list[Bound] = Field(default_factory=list)
    residuals: list[ResidualBlock] = Field(default_factory=list)
    weights: list[WeightBlock] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_residual_keys(self) -> "ProblemSpec":
        keys: set[ResidualKey] = set()
        for r in self.residuals:
            k = r.key()
            if k in keys:
                raise ValueError(f"残差块键重复：{k}")
            keys.add(k)
        return self

    def residual_keys(self) -> list[ResidualKey]:
        return [r.key() for r in self.residuals]

    def bounds_for(self, indicator: str) -> list[Bound]:
        return [b for b in self.bounds if b.indicator == indicator]

    def to_dict(self) -> dict:
        return self.model_dump(mode="json")