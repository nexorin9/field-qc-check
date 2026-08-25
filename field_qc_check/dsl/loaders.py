"""Excel / JSON 加载器：脱敏样例 → DSL 实例 + 字段映射。

责任：
- 列名归一（trim + case-insensitive 兼容）；
- 唯一键 `(department_code, disease_icd10, month)` 冲突抛 ``ValueError``；
- 口径标签注入（``policy_version`` + ``source`` 写入每个 ``ResidualBlock``）；
- 缺字段（单元格空）保留为 ``unobserved=True``，并按 spec §4 降权至 0.1。

``build_problem`` 仅负责**拼装** ``ProblemSpec``（pydantic 契约），不调求解器。
求解器侧（task 5）使用 ``dsl.expand.build_problem`` 把 ``ProblemSpec`` 转成
运行时 ``Problem`` 制品。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Union

import pandas as pd
from pydantic import ValidationError

from field_qc_check.schemas.indicator import (
    NUMERIC_FIELDS,
    ExcelRow,
    validate_excel_rows,
)
from field_qc_check.schemas.policy import RedlineJSON
from field_qc_check.schemas.problem import (
    Bound as PBound,
    ParameterBlock as PParameterBlock,
    ProblemSpec,
    ResidualBlock as PResidualBlock,
    WeightBlock,
)


# 加载器专属列名别名：把常见院内 Excel 表头（中文 / 全角空格 / 大小写）归一到
# schema 字段名。本项目内 Excel 列名稳定为英文 snake_case；以下别名主要承担
# 防御性归一（trim + 大小写）以兼容手工编辑的 Excel 导出。
_COLUMN_ALIASES: dict[str, str] = {
    "department_code": "department_code",
    "department_name": "department_name",
    "disease_icd10": "disease_icd10",
    "month": "month",
}


# 缺字段降权值（spec §4）：单元格空 → 权重 0.1
UNOBSERVED_WEIGHT = 0.1
OBSERVED_WEIGHT = 1.0


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    """列名归一：trim + strip 全角空格 + case-insensitive 匹配。

    内部约定 schema 字段名集合 = ``{department_code, department_name,
    disease_icd10, month} ∪ NUMERIC_FIELDS``。若列名匹配不到则保持原值，
    由后续 schema 校验报错。
    """

    def _key(s: str) -> str:
        return str(s).strip().replace("　", " ").strip()

    rename_map: dict[str, str] = {}
    valid_targets = set(_COLUMN_ALIASES.keys()) | set(NUMERIC_FIELDS)
    for col in df.columns:
        norm = _key(col).lower()
        # 精确匹配
        for target in valid_targets:
            if norm == target.lower():
                rename_map[col] = target
                break
    return df.rename(columns=rename_map)


def _coerce_numeric_cell(value) -> object:
    """Excel 单元格 → Python 标量。

    - ``None`` / ``NaN`` / 空字符串 / 空白 → ``None``（表示 unobserved）；
    - 整数 → ``int``；其余 → ``float``；
    - 解析失败抛 ``ValueError``（由 schema 层报错更明确）。
    """

    if value is None:
        return None
    # pandas NaN / NaT
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        # 不在本层解析，让 schema 校验报错
        return s
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        return float(value)
    return value


def _row_to_dict(row: pd.Series) -> dict:
    """单行 pandas Series → schema 友好 dict。"""

    out: dict = {}
    for col, value in row.items():
        out[col] = _coerce_numeric_cell(value)
    return out


def load_indicators(
    path: Union[str, Path],
    *,
    sheet_name: object = 0,
) -> tuple[list[ExcelRow], list[int]]:
    """读取指标 Excel，返回 (合法 ``ExcelRow`` 列表, 非法行索引)。

    - 缺整列 → 报错（schema 要求必填字段都在）；
    - 单元格空 → ``None``（保留行，``unobserved=True`` 在 build_problem 标）；
    - 唯一键 `(department_code, disease_icd10, month)` 冲突 → ``ValueError``。

    参数：
    - ``path``: .xlsx 文件路径；
    - ``sheet_name``: 默认读第一个 sheet（int 0）。
    """

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"指标 Excel 不存在：{p}")

    df = pd.read_excel(p, sheet_name=sheet_name, dtype=object)
    if df.empty:
        return [], []

    df = _normalize_columns(df)

    # 必填列检测
    required = {"department_code", "department_name", "disease_icd10", "month"}
    missing_cols = required - set(df.columns)
    if missing_cols:
        raise ValueError(
            f"指标 Excel 缺少必填列 {sorted(missing_cols)}；当前列：{list(df.columns)}"
        )

    raw_rows: list[dict] = [_row_to_dict(row) for _, row in df.iterrows()]
    valid, bad = validate_excel_rows(raw_rows)

    # 唯一键冲突
    seen: set[tuple[str, str, str]] = set()
    for row in valid:
        k = row.key()
        if k in seen:
            raise ValueError(
                f"指标 Excel 唯一键 (department_code, disease_icd10, month) "
                f"冲突：{k}（同科室同病种同月只能出现一行）"
            )
        seen.add(k)

    return valid, bad


def load_policy(path: Union[str, Path]) -> RedlineJSON:
    """读取制度红线 JSON → ``RedlineJSON``。"""

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"制度红线 JSON 不存在：{p}")
    raw = json.loads(p.read_text(encoding="utf-8"))
    try:
        return RedlineJSON.model_validate(raw)
    except ValidationError as e:
        raise ValueError(f"制度红线 JSON 校验失败：{e}") from e


def build_problem(
    indicators: list[ExcelRow],
    policy: RedlineJSON,
    baseline_window: int = 6,
) -> ProblemSpec:
    """从 ``indicators`` + ``policy`` 拼装 ``ProblemSpec``（pydantic 契约）。

    行为：
    - ``parameters``：每个 policy indicator 一条，``baseline=None``（求解器
      阶段由 baseline 计算器填），``weight=1.0``；
    - ``bounds``：从 ``policy.entries`` 转 ``PBound``（lower / upper / unit）；
    - ``residuals``：每个 ``ExcelRow`` × 每个 policy indicator 一条 ``ResidualBlock``
      —— ``observed`` 为该指标值；缺字段则 ``observed=None`` + ``unobserved=True``；
      ``source`` = ``policy_version/source`` 拼接；
    - ``weights``：每个残差键默认 ``OBSERVED_WEIGHT``，缺字段降为
      ``UNOBSERVED_WEIGHT``（spec §4）。
    """

    if not 1 <= baseline_window <= 24:
        raise ValueError(
            f"baseline_window 必须在 [1, 24] 内，收到 {baseline_window}"
        )

    policy_indicators = policy.indicators()
    policy_version = policy.policy_version
    top_source = policy.source

    # 查表：indicator -> RedlineEntry.source（口径标签）
    source_by_indicator: dict[str, str] = {e.indicator: e.source for e in policy.entries}

    # ---- parameters ----
    parameters: list[PParameterBlock] = [
        PParameterBlock(indicator=ind, baseline=None, weight=OBSERVED_WEIGHT)
        for ind in policy_indicators
    ]

    # ---- bounds ----
    bounds: list[PBound] = [
        PBound(
            indicator=e.indicator,
            lower=e.lower_bound,
            upper=e.upper_bound,
            unit=e.unit,
        )
        for e in policy.entries
    ]

    # ---- residuals + weights ----
    residuals: list[PResidualBlock] = []
    weights: list[WeightBlock] = []
    seen_residual_keys: set[tuple[str, str, str, str]] = set()

    for row in indicators:
        for indicator in policy_indicators:
            obs = getattr(row, indicator, None)
            unobserved = obs is None
            residual_key = (row.department_code, row.disease_icd10, row.month, indicator)

            # 同一 (dept, disease, month, indicator) 不能出现两次；
            # load_indicators 已保证 Excel 行不重复，但此处仍守一次。
            if residual_key in seen_residual_keys:
                raise ValueError(
                    f"残差键重复：{residual_key}（同指标在 policy 中只应产生一条残差）"
                )
            seen_residual_keys.add(residual_key)

            entry_source = source_by_indicator.get(indicator, top_source)
            source_label = f"{policy_version}/{entry_source}"

            residual = PResidualBlock(
                department_code=row.department_code,
                department_name=row.department_name,
                disease_icd10=row.disease_icd10,
                month=row.month,
                indicator=indicator,
                observed=None if unobserved else float(obs),
                baseline=None,
                residual=None,
                z_score=None,
                priority=None,
                bound_violated=False,
                unobserved=unobserved,
                policy_version=policy_version,
                source=source_label,
            )
            residuals.append(residual)

            weight_value = UNOBSERVED_WEIGHT if unobserved else OBSERVED_WEIGHT
            weights.append(
                WeightBlock(
                    department_code=row.department_code,
                    disease_icd10=row.disease_icd10,
                    month=row.month,
                    indicator=indicator,
                    weight=weight_value,
                )
            )

    return ProblemSpec(
        policy_version=policy_version,
        baseline_window_months=baseline_window,
        parameters=parameters,
        bounds=bounds,
        residuals=residuals,
        weights=weights,
    )


__all__ = [
    "load_indicators",
    "load_policy",
    "build_problem",
    "UNOBSERVED_WEIGHT",
    "OBSERVED_WEIGHT",
]
