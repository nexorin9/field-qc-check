"""声明式 Problem 的运行时 dataclass。

命名直接沿用源主路径的 ParameterBlock / Bound / ResidualBlock —— 不同点
在于：此处为**纯 dataclass**（不依赖 pydantic），可被 ``scipy.least_squares``
直接消费与哈希；``canonical_json()`` 输出稳定序列化，供 ledger / 哈希
复用。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_template_specializations.py`` 的元组展开 + 制品
  工厂模式；
- ``scripts/make_docs.py`` 的 ``canonical`` 表示（确定性序列化）。

注：自 task 15 起，``canonical_json`` / ``compute_problem_hash`` 统一
来自 ``field_qc_check.utils``；本模块保留旧入口作为 re-export，便于
现有 ``from field_qc_check.dsl.problem import canonical_json`` 调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

from field_qc_check.utils.canonical import canonical_json
from field_qc_check.utils.hash import compute_problem_hash


ResidualKey = tuple[str, str, str, str]  # (department_code, disease_icd10, month, indicator)


@dataclass
class ParameterBlock:
    """一组参数（按 indicator 维度）。"""

    indicator: str
    baseline: Optional[float] = None
    weight: float = 1.0


@dataclass
class Bound:
    """一条 bound（与 ``schemas.policy.RedlineEntry`` 对应）。"""

    indicator: str
    lower: Optional[float] = None
    upper: Optional[float] = None
    unit: str = "count"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ResidualBlock:
    """一条残差记录：某 (科室, 单病种, 月) 上某指标的偏差。"""

    department_code: str
    department_name: str
    disease_icd10: str
    month: str
    indicator: str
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

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Problem:
    """运行时 Problem 制品（一个 policy_version 下的一份制品）。

    ``meta`` 字段用于容纳 policy_version / baseline_window / factory_tag
    等元信息，便于审计。
    """

    parameters: list[ParameterBlock] = field(default_factory=list)
    bounds: list[Bound] = field(default_factory=list)
    residuals: list[ResidualBlock] = field(default_factory=list)
    weights: dict[ResidualKey, float] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    def canonical(self) -> str:
        """序列化供哈希 / 落盘。"""

        return canonical_json(self.to_dict())

    def problem_hash(self) -> str:
        return compute_problem_hash(self.to_dict())

    def to_dict(self) -> dict:
        # 将 tuple key 序列化为 sorted list，便于跨平台稳定
        weights_list = [
            {"key": list(k), "weight": v}
            for k, v in sorted(self.weights.items(), key=lambda kv: kv[0])
        ]
        return {
            "parameters": [asdict(p) for p in self.parameters],
            "bounds": [asdict(b) for b in self.bounds],
            "residuals": [r.to_dict() for r in self.residuals],
            "weights": weights_list,
            "meta": self.meta,
        }
