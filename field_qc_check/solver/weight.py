"""weight 计算器：缺字段降权 + 可信度评分（task 18 / spec §4）。

设计
====

**核心语义**：

- 权重 ∈ ``[0.1, 1.0]``；
- 正常观测 → ``1.0``（可信度满分）；
- 缺字段（``observed is None``）→ ``0.1``（保留残差行参与权重累加，但
  拟合阶段实质不参与求解 —— ``solver.fit`` 把 ``weight=0`` 行残差归零；
  本模块用 ``0.1`` 作为「**降权**」语义而非「剔除」）；
- ``policy.policy_version`` 缺字段 → 抛 ``ValidationError``（与
  ``schemas.policy.RedlineJSON`` 顶层的 version 必填语义一致）。

**为什么是 0.1 而不是 0**：降权而非剔除，让 ``ledger`` 仍记录该残差行
供人工 review（spec §4「缺字段降权而非剔除」）。``0.1`` 是约定的「极低
可信度」阈值，与 ``dsl.loaders.UNOBSERVED_WEIGHT`` 等价。

**输入兼容**：

- ``observations``：``ExcelRow`` 列表（pydantic），按指标字段读取；
  也接受任何带 ``(department_code, disease_icd10, month)`` + 指标字段的
  轻量 row 对象；
- ``policy``：``RedlineJSON``；本模块按 ``policy.indicators()`` 展开权重，
  ``policy_version`` 用于错误信息与一致性校验。

**输出**：``dict[ResidualKey, float]``，key = ``(dept, disease, month,
indicator)``；便于 ``solver.fit`` / ``ledger`` 直接消费。

参考来源（仅作模式证据，禁写 README）：
- 源仓库「参数 → bound → 残差三件套」的稳定接口形态 → 本模块的
  ``compute_weights`` API 形态（输入 → 确定性输出）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence, Union

from pydantic import ValidationError

from field_qc_check.dsl.problem import ResidualKey
from field_qc_check.schemas.indicator import NUMERIC_FIELDS, ExcelRow
from field_qc_check.schemas.policy import RedlineJSON


# 权重常量（与 dsl.loaders.UNOBSERVED_WEIGHT / OBSERVED_WEIGHT 保持一致）
OBSERVED_WEIGHT = 1.0
UNOBSERVED_WEIGHT = 0.1
MIN_WEIGHT = 0.1
MAX_WEIGHT = 1.0


# 输入兼容：ExcelRow（pydantic）或任何带 (dept, disease, month) + 指标字段的对象
WeightInput = Union[ExcelRow, object]


@dataclass
class WeightMap:
    """``compute_weights`` 的产物 + 诊断字段。"""

    values: dict[ResidualKey, float] = field(default_factory=dict)
    policy_version: Optional[str] = None
    # 诊断：缺字段键数 / 总键数
    n_unobserved: int = 0
    n_observed: int = 0
    # 校验状态
    validated: bool = False

    def to_dict(self) -> dict:
        sorted_items = [
            {"key": list(k), "weight": v}
            for k, v in sorted(self.values.items(), key=lambda kv: kv[0])
        ]
        return {
            "values": sorted_items,
            "policy_version": self.policy_version,
            "n_unobserved": self.n_unobserved,
            "n_observed": self.n_observed,
            "validated": self.validated,
        }


def _row_observed(row: WeightInput, indicator: str) -> bool:
    """row 上指定 indicator 是否实际观测到。

    ExcelRow / 类 row 对象：直接 ``getattr(row, indicator, None)``，
    非 None 视为已观测。
    """

    try:
        v = getattr(row, indicator, None)
    except Exception:  # noqa: BLE001
        return False
    return v is not None


def _ensure_policy_version(policy: RedlineJSON) -> str:
    """确保 ``policy.policy_version`` 存在；缺失抛 ``ValidationError``。"""

    version = getattr(policy, "policy_version", None)
    if not version or not isinstance(version, str):
        raise ValidationError.from_exception_data(
            "RedlineJSON",
            [
                {
                    "type": "missing",
                    "loc": ("policy_version",),
                    "input": policy,
                    "msg": "policy.policy_version 必填且必须为非空字符串",
                }
            ],
        )
    return version


def compute_weights(
    observations: Sequence[WeightInput],
    *,
    policy: RedlineJSON,
) -> dict[ResidualKey, float]:
    """按 ``observations × policy.indicators`` 计算每个残差键的权重。

    Parameters
    ----------
    observations
        ``ExcelRow`` 列表（或类 row 对象），每行含
        ``(department_code, disease_icd10, month)`` + 指标字段。
    policy
        ``RedlineJSON``；``policy.indicators()`` 决定展开哪些指标；
        ``policy.policy_version`` 必填。

    Returns
    -------
    dict[ResidualKey, float]
        key = ``(dept, disease, month, indicator)``；
        正常 = 1.0，缺字段 = 0.1。

    Raises
    ------
    ValidationError
        ``policy.policy_version`` 为空 / None / 非字符串。

    Notes
    -----
    - 权重 ∈ ``[0.1, 1.0]``，硬约束；
    - 同一 ``(dept, disease, month)`` 多次出现时，**最后一条**生效；
      与 ``dsl.loaders`` 的「唯一键冲突抛错」约定一致 —— 上游已守住
      本模块不会收到冲突行。
    """

    version = _ensure_policy_version(policy)
    indicators = list(policy.indicators())

    out: dict[ResidualKey, float] = {}

    for row in observations:
        dept = getattr(row, "department_code", None)
        disease = getattr(row, "disease_icd10", None)
        month = getattr(row, "month", None)
        if dept is None or disease is None or month is None:
            # 行缺三键 → 跳过（loaders 已保证必有，此处仅防御）
            continue

        for indicator in indicators:
            key: ResidualKey = (dept, disease, month, indicator)
            if _row_observed(row, indicator):
                out[key] = OBSERVED_WEIGHT
            else:
                out[key] = UNOBSERVED_WEIGHT

    return out


def compute_weight_map(
    observations: Sequence[WeightInput],
    *,
    policy: RedlineJSON,
) -> WeightMap:
    """带诊断的权重计算（``compute_weights`` 的结构化版本）。

    Returns
    -------
    WeightMap
        ``values`` + ``policy_version`` + ``n_unobserved`` / ``n_observed``
        + ``validated=True``。
    """

    values = compute_weights(observations, policy=policy)
    n_unobserved = sum(1 for v in values.values() if v <= MIN_WEIGHT + 1e-9)
    n_observed = len(values) - n_unobserved
    return WeightMap(
        values=values,
        policy_version=getattr(policy, "policy_version", None),
        n_unobserved=n_unobserved,
        n_observed=n_observed,
        validated=True,
    )


def validate_weight(w: float) -> float:
    """校验单个权重 ∈ ``[MIN_WEIGHT, MAX_WEIGHT]``，非法抛 ``ValueError``。"""

    if w < MIN_WEIGHT or w > MAX_WEIGHT:
        raise ValueError(
            f"weight 必须在 [{MIN_WEIGHT}, {MAX_WEIGHT}] 内，收到 {w}"
        )
    return float(w)


__all__ = [
    "OBSERVED_WEIGHT",
    "UNOBSERVED_WEIGHT",
    "MIN_WEIGHT",
    "MAX_WEIGHT",
    "WeightInput",
    "WeightMap",
    "compute_weights",
    "compute_weight_map",
    "validate_weight",
]