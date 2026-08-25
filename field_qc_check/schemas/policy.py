"""制度红线 JSON schema（院内 + 卫健委）。"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


POLICY_UNIT_ENUM = ("percent", "count", "days", "per_1000_days")

# 制度红线 version 形如 v1.0 / v2.3.1；强制 v 前缀 + 数字段
_VERSION_RE = re.compile(r"^v\d+(\.\d+){1,2}$")


class RedlineEntry(BaseModel):
    """单条制度红线。"""

    model_config = ConfigDict(extra="forbid")

    indicator: str = Field(..., min_length=1)
    lower_bound: Optional[float] = Field(default=None)
    upper_bound: Optional[float] = Field(default=None)
    unit: Literal["percent", "count", "days", "per_1000_days"]
    version: str = Field(..., pattern=r"^v\d+(\.\d+){1,2}$")
    source: str = Field(default="院内", max_length=128)

    @model_validator(mode="after")
    def _validate_bounds(self) -> "RedlineEntry":
        if self.lower_bound is None and self.upper_bound is None:
            raise ValueError("lower_bound / upper_bound 至少填一个")
        if (
            self.lower_bound is not None
            and self.upper_bound is not None
            and self.lower_bound > self.upper_bound
        ):
            raise ValueError(
                f"lower_bound({self.lower_bound}) > upper_bound({self.upper_bound})"
            )
        if not _VERSION_RE.match(self.version):
            raise ValueError(f"version 形如 'v1.0'，收到 {self.version!r}")
        return self


class RedlineJSON(BaseModel):
    """制度红线 JSON 整体（顶层 entries 列表 + policy_version）。"""

    model_config = ConfigDict(extra="forbid")

    policy_version: str = Field(..., pattern=r"^v\d+(\.\d+){1,2}$")
    source: str = Field(default="院内", max_length=128)
    entries: list[RedlineEntry] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_version(self) -> "RedlineJSON":
        # 顶层 policy_version 与每条 entry.version 应保持一致
        for e in self.entries:
            if e.version != self.policy_version:
                raise ValueError(
                    f"entry.version={e.version} 与顶层 policy_version={self.policy_version} 不一致"
                )
        # 同一 indicator 只能出现一次（避免歧义）
        indicators = [e.indicator for e in self.entries]
        if len(set(indicators)) != len(indicators):
            raise ValueError(f"同一 indicator 出现多条红线：{indicators}")
        return self

    def get(self, indicator: str) -> Optional[RedlineEntry]:
        for e in self.entries:
            if e.indicator == indicator:
                return e
        return None

    def indicators(self) -> list[str]:
        return [e.indicator for e in self.entries]