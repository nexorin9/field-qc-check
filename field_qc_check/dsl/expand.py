"""笛卡尔展开 + factory dispatch。

参考来源：
- ``源仓库/generate_template_specializations.py`` 的 ``SPECIALIZATIONS``
  元组列表 → 工厂条件分发；
- ``scripts/make_docs.py`` 的确定性产物生成。

``SPECIALIZATIONS`` 是一份 policy_version → 制品策略的映射；同一份输入
(indicators + policy) 在不同 policy_version 下应得到不同的 Problem 制品
（如 v1 抗菌药红线 60%、v2 收紧到 50%）。
"""

from __future__ import annotations

from typing import Callable, Iterable

from field_qc_check.schemas.problem import (
    Bound as PBound,
    ParameterBlock as PParameterBlock,
    ProblemSpec,
    ResidualBlock as PResidualBlock,
    WeightBlock,
)
from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
    ResidualKey,
    compute_problem_hash,
)


# 上述 PResidualBlock / PParameterBlock / PBound 引用自 schemas 层；本模块
# 用它们作为输入契约（pydantic 校验过），输出 dsl dataclass 供 solver/ledger。


# 参考源 SPECIALIZATIONS 的同构：每个 tuple = (policy_version, 取最严策略,
# 是否启用 fallback baseline)。本项目用 dispatch 选择不同 Problem 制品。
SPECIALIZATIONS: list[tuple[str, str, bool]] = [
    ("v1.0", "strictest", False),
    ("v1.1", "strictest", False),
    ("v2.0", "strictest", True),
    ("v2.1", "strictest", True),
]


# 不同 policy_version 的工厂策略：返回 (bounds 取最严规则, baseline 是否
# 回退全局均值)
def _strictest_bounds(bounds: list[Bound]) -> list[Bound]:
    """同名 indicator 多条 bound 取最严：lower 取 max、upper 取 min。"""

    grouped: dict[str, list[Bound]] = {}
    for b in bounds:
        grouped.setdefault(b.indicator, []).append(b)

    out: list[Bound] = []
    for indicator, items in grouped.items():
        lower = max((b.lower for b in items if b.lower is not None), default=None)
        upper = min((b.upper for b in items if b.upper is not None), default=None)
        unit = items[0].unit
        out.append(Bound(indicator=indicator, lower=lower, upper=upper, unit=unit))
    return out


def _strictest_bounds_relaxed(bounds: list[Bound]) -> list[Bound]:
    """v2+: 同 _strictest_bounds，但额外允许 None 缺失（fallback baseline）。"""

    return _strictest_bounds(bounds)


def _p_residual_to_dsl(r: PResidualBlock) -> ResidualBlock:
    return ResidualBlock(
        department_code=r.department_code,
        department_name=r.department_name,
        disease_icd10=r.disease_icd10,
        month=r.month,
        indicator=r.indicator,
        observed=r.observed,
        baseline=r.baseline,
        residual=r.residual,
        z_score=r.z_score,
        priority=r.priority,
        bound_violated=r.bound_violated,
        unobserved=r.unobserved,
        policy_version=r.policy_version,
        source=r.source,
    )


def _p_bound_to_dsl(b: PBound) -> Bound:
    return Bound(
        indicator=b.indicator,
        lower=b.lower,
        upper=b.upper,
        unit=b.unit,
    )


def _p_param_to_dsl(p: PParameterBlock) -> ParameterBlock:
    return ParameterBlock(
        indicator=p.indicator,
        baseline=p.baseline,
        weight=p.weight,
    )


def expand_residuals(spec: ProblemSpec) -> list[ResidualBlock]:
    """把 spec.residuals（pydantic）转换成 dsl dataclass。

    注：笛卡尔展开发生在 ``build_problem`` 阶段（loader 把指标 × 病种 × 月
    笛卡尔积成残差行后写入 spec.residuals），此处做 pydantic → dataclass
    转换便于 ``dataclasses.asdict`` 序列化。
    """

    return [_p_residual_to_dsl(r) for r in spec.residuals]


def expand_parameters(spec: ProblemSpec) -> list[ParameterBlock]:
    """spec.parameters（pydantic）→ dsl dataclass。"""

    return [_p_param_to_dsl(p) for p in spec.parameters]


def build_problem(
    spec: ProblemSpec,
    *,
    bounds_strategy: str = "strictest",
    fallback_baseline: bool = False,
) -> Problem:
    """从 ``ProblemSpec`` 构建运行时 ``Problem`` 制品。

    责任：
    - 取最严 bound（按 strategy）；
    - 收集 weight 字典；
    - 把 policy_version / strategy / fallback 写入 meta，便于审计。
    """

    if bounds_strategy == "strictest":
        bounds = _strictest_bounds(list(spec.bounds))
    elif bounds_strategy == "strictest_relaxed":
        bounds = _strictest_bounds_relaxed(list(spec.bounds))
    else:
        raise ValueError(f"未知 bounds_strategy: {bounds_strategy}")

    weights: dict[ResidualKey, float] = {}
    for w in spec.weights:
        weights[(w.department_code, w.disease_icd10, w.month, w.indicator)] = float(w.weight)

    return Problem(
        parameters=expand_parameters(spec),
        bounds=bounds,
        residuals=expand_residuals(spec),
        weights=weights,
        meta={
            "policy_version": spec.policy_version,
            "baseline_window_months": spec.baseline_window_months,
            "bounds_strategy": bounds_strategy,
            "fallback_baseline": fallback_baseline,
            "factory_tag": f"{spec.policy_version}/{bounds_strategy}",
        },
    )


def build_factory_dispatch(spec: ProblemSpec) -> Problem:
    """按 ``SPECIALIZATIONS`` 元组选择具体 Problem 制品。

    参考源 ``generate_template_specializations.py`` 的
    ``GenerateFactoryConditional`` 模式：每个 (policy_version, strategy, fb)
    组合产出一条独立路径；不在表内的 policy_version 回退到 strictest +
    fallback_baseline=True。
    """

    pv = spec.policy_version
    match = next(
        ((s, fb) for (v, s, fb) in SPECIALIZATIONS if v == pv),
        None,
    )
    if match is None:
        return build_problem(spec, bounds_strategy="strictest", fallback_baseline=True)
    strategy, fallback = match
    return build_problem(
        spec,
        bounds_strategy=strategy,
        fallback_baseline=fallback,
    )


def problem_hash_for(problem: Problem) -> str:
    """方便 ledger 复用。"""

    return problem.problem_hash()