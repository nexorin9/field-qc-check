"""priority_dsl.py — 让优先级规则可在 YAML 配置 + 运行时生效。

设计要点
========

**YAML 结构**（默认 ``config/priority_rules.yaml``）：

.. code-block:: yaml

    rules:
      - name: bound_violated_force_high
        condition: bound_violated   # bound 越界 → 强制级别
        level: high
        note: 制度红线越界 → 强制 high
      - name: z_score_ge_2
        condition: "z_score>=2"      # z_score 阈值（首个匹配胜）
        level: high
        note: |z| ≥ 2 → high
      - name: z_score_ge_1
        condition: "z_score>=1"
        level: med
        note: |z| ≥ 1 → med
      - name: unobserved_downgrade
        condition: unobserved       # 降档修饰符
        level: low
        note: 缺字段 → 在基础级别上降一档（low 不再降）

**condition 支持**：

- ``bound_violated``（字符串）/ ``{"type": "bound_violated"}``（dict）
- ``unobserved``
- ``z_score>=N`` / ``z_score<=N`` 字符串；或 ``{"type": "z_score", "op": "ge|le", "threshold": N}`` dict

**apply_rules 行为**（与 ``priority.rank`` 语义一致）：

1. 遍历规则列表
2. ``bound_violated`` 命中 → 立即返回 ``rule.level``（不降档）
3. ``z_score>=N`` / ``z_score<=N`` 命中 → 设为 **base level**（首个匹配胜）
4. ``unobserved`` 命中 → 标记降档（对 base level 降一档，low 不再降）
5. base level 为空 → 默认 ``low``
6. 否则返回 base level

**允许后续在不改代码下调整规则**——仅替换 YAML 文件即可生效。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

import yaml
from yaml import YAMLError

from field_qc_check.solver.priority import (
    HIGH,
    LOW,
    MED,
    _downgrade,
    _safe_abs_z,
)
from field_qc_check.solver.residual import ResidualRow


# 合法 level 集合（避免字符串散落）
VALID_LEVELS = {HIGH, MED, LOW}

# condition.type 合法值
VALID_CONDITION_TYPES = {"bound_violated", "z_score", "unobserved"}


class PriorityDSLError(ValueError):
    """priority rules YAML 加载 / 解析 / 校验错误。"""


# ---------------- Condition / Rule dataclass ----------------


@dataclass(frozen=True)
class Condition:
    """条件：condition 字段解析后的中间表示。"""

    type: str  # "bound_violated" | "z_score" | "unobserved"
    op: Optional[str] = None  # "ge" | "le"，仅 z_score 类型用
    threshold: Optional[float] = None  # 仅 z_score 类型用

    def match(self, row: ResidualRow) -> bool:
        """判断 row 是否命中本条件。"""

        if self.type == "bound_violated":
            return bool(row.bound_violated)
        if self.type == "unobserved":
            return bool(row.unobserved)
        if self.type == "z_score":
            z_abs = _safe_abs_z(row)
            if self.op == "ge":
                return z_abs >= (self.threshold or 0.0)
            if self.op == "le":
                return z_abs <= (self.threshold or 0.0)
            return False
        return False


@dataclass(frozen=True)
class Rule:
    """单条规则：name + condition + level + note。"""

    name: str
    condition: Condition
    level: str
    note: str = ""


# ---------------- condition 解析 ----------------


def _parse_condition(raw: Any) -> Condition:
    """解析 condition 字段（字符串或 dict）。"""

    if isinstance(raw, str):
        s = raw.strip()
        if s == "bound_violated":
            return Condition(type="bound_violated")
        if s == "unobserved":
            return Condition(type="unobserved")
        if s.startswith("z_score"):
            # 支持 "z_score>=N" / "z_score<=N" / "z_score>N" / "z_score<N"
            for op_str, op in [(">=", "ge"), ("<=", "le"), (">", "gt"), ("<", "lt")]:
                prefix = f"z_score{op_str}"
                if s.startswith(prefix):
                    body = s[len(prefix):].strip()
                    try:
                        threshold = float(body)
                    except ValueError as e:
                        raise PriorityDSLError(
                            f"z_score 阈值解析失败：{raw!r} → {e}"
                        ) from e
                    return Condition(type="z_score", op=op, threshold=threshold)
            raise PriorityDSLError(
                f"z_score 条件格式非法：{raw!r}（仅支持 z_score>=N / z_score<=N）"
            )
        raise PriorityDSLError(f"未知 condition 字符串：{raw!r}")

    if isinstance(raw, dict):
        cond_type = raw.get("type")
        if cond_type not in VALID_CONDITION_TYPES:
            raise PriorityDSLError(
                f"未知 condition.type：{cond_type!r}；仅支持 {sorted(VALID_CONDITION_TYPES)}"
            )
        if cond_type == "bound_violated":
            return Condition(type="bound_violated")
        if cond_type == "unobserved":
            return Condition(type="unobserved")
        # z_score
        op = raw.get("op", "ge")
        if op not in {"ge", "le", "gt", "lt"}:
            raise PriorityDSLError(
                f"z_score op 非法：{op!r}；仅支持 ge/le/gt/lt"
            )
        threshold = raw.get("threshold")
        if threshold is None:
            raise PriorityDSLError(f"z_score 条件缺 threshold：{raw!r}")
        try:
            threshold_f = float(threshold)
        except (TypeError, ValueError) as e:
            raise PriorityDSLError(
                f"z_score 阈值解析失败：{threshold!r} → {e}"
            ) from e
        return Condition(type="z_score", op=op, threshold=threshold_f)

    raise PriorityDSLError(
        f"condition 必须是字符串或 dict，实际：{type(raw).__name__}"
    )


# ---------------- 单条规则校验 ----------------


def _validate_rule_dict(rule: Any, idx: int) -> dict:
    """单条规则 dict 字段校验。"""

    if not isinstance(rule, dict):
        raise PriorityDSLError(
            f"rules[{idx}] 必须是 dict，实际：{type(rule).__name__}"
        )
    name = rule.get("name")
    if not isinstance(name, str) or not name.strip():
        raise PriorityDSLError(f"rules[{idx}].name 必填且非空字符串")
    if "condition" not in rule:
        raise PriorityDSLError(f"rules[{idx}](name={name}) 缺 condition 字段")
    level = rule.get("level")
    if level not in VALID_LEVELS:
        raise PriorityDSLError(
            f"rules[{idx}](name={name}).level={level!r} 非法；"
            f"仅支持 {sorted(VALID_LEVELS)}"
        )
    return rule


# ---------------- load_rules ----------------


def load_rules_from_dict(data: dict) -> list[Rule]:
    """从 dict 加载（便于测试 + 程序化构造）。"""

    if not isinstance(data, dict):
        raise PriorityDSLError(
            f"data 必须是 dict，实际：{type(data).__name__}"
        )
    rules_raw = data.get("rules")
    if not isinstance(rules_raw, list):
        raise PriorityDSLError("rules 字段必须是 list")
    if not rules_raw:
        raise PriorityDSLError("rules 不能为空（至少 1 条）")

    rules: list[Rule] = []
    for idx, raw in enumerate(rules_raw):
        validated = _validate_rule_dict(raw, idx)
        cond = _parse_condition(validated["condition"])
        rules.append(
            Rule(
                name=validated["name"],
                condition=cond,
                level=validated["level"],
                note=str(validated.get("note", "")),
            )
        )
    return rules


def load_rules(path: Union[str, Path]) -> list[Rule]:
    """从 YAML 文件加载规则列表。

    找不到文件 / YAML 解析失败 / 字段缺失 / level 非法等都会抛 ``PriorityDSLError``。
    """

    p = Path(path)
    if not p.exists():
        raise PriorityDSLError(f"priority rules 文件不存在：{p}")

    try:
        with p.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except YAMLError as e:
        raise PriorityDSLError(f"YAML 解析失败：{p} → {e}") from e

    if data is None:
        raise PriorityDSLError(f"YAML 文件为空：{p}")

    return load_rules_from_dict(data)


# ---------------- apply_rules ----------------


def apply_rules(row: ResidualRow, rules: list[Rule]) -> str:
    """应用规则列表给 ``ResidualRow`` 打优先级。

    行为（与 ``priority.rank`` 语义一致）：

    1. ``bound_violated`` 规则命中 → 立即返回 forced level（不降档）
    2. ``z_score>=N`` / ``z_score<=N`` 规则命中 → 设为 base level（首个匹配胜）
    3. ``unobserved`` 规则命中 → 对 base level 降一档（low 不再降）
    4. base level 为空 → 默认 ``low``
    5. 否则返回 base level

    空 ``rules`` 列表 → 全部走默认 ``low``（无规则 → 无命中 → 默认）。
    """

    forced_level: Optional[str] = None
    base_level: Optional[str] = None
    downgrade = False

    for rule in rules:
        if not rule.condition.match(row):
            continue
        if rule.condition.type == "bound_violated":
            # bound 越界 → 强制返回，不降档（与 priority.rank 一致）
            return rule.level
        if rule.condition.type == "z_score":
            if base_level is None:
                base_level = rule.level
        elif rule.condition.type == "unobserved":
            downgrade = True

    if base_level is None:
        base_level = LOW

    if downgrade:
        return _downgrade(base_level)
    return base_level
