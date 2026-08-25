"""DSL 层：声明式 Problem（运行时 dataclass）+ 笛卡尔展开 + 制品工厂。

领养自参考仓库的元组 → 工厂分发模式（见 ``SPECIALIZATIONS`` 列表 + 按
policy_version 选择具体 Problem 制品）。改动语言可，**主路径**（声明式输入 →
笛卡尔展开 → 制品选择 → 求解）不动。
"""

from field_qc_check.dsl.problem import (
    Problem,
    ParameterBlock,
    ResidualBlock,
    Bound,
    ResidualKey,
    canonical_json,
    compute_problem_hash,
)
from field_qc_check.dsl.expand import (
    expand_residuals,
    expand_parameters,
    build_problem,
    build_factory_dispatch,
)

__all__ = [
    "Problem",
    "ParameterBlock",
    "ResidualBlock",
    "Bound",
    "ResidualKey",
    "canonical_json",
    "compute_problem_hash",
    "expand_residuals",
    "expand_parameters",
    "build_problem",
    "build_factory_dispatch",
]