"""滚动 baseline 计算器：核心差异化子模块（task 17 / spec §4）。

设计
====

**主路径**：按 ``(department_code, disease_icd10, month)`` 分组；对每组
按 month 升序排；对每个月每个 indicator 取**前 ``window`` 个月**（不
含本期）的历史观测算术均值，作为本期 baseline。

**口径锁定**：``policy_version`` 是 baseline map 的 lock —— 不同版本的
baseline 互相隔离，不会因数据混入而污染。每次调用 ``rolling_baseline()``
返回独立的 :class:`BaselineMap`，便于审计与回放。

**缺字段处理**：``observed is None`` → 不参与均值（``weight=0``）；
``observed is not None`` → 参与均值（``weight=1``）。

**窗口不足回退**：若 ``(dept, disease, indicator)`` 历史窗口内没有任何
观测 → 回退到**该 indicator 全局均值**（同 ``policy_version`` 内所有
``(dept, disease)`` 组的均值）。全局均值仍按 ``unobserved`` 过滤。

**输入兼容**：同时接受 ``ExcelRow``（pydantic）和 ``ResidualBlock``
（dataclass）作为输入 —— 通过统一 ``_row_get(row, indicator)`` 读取。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence, Union

from field_qc_check.dsl.problem import ResidualKey
from field_qc_check.schemas.indicator import ExcelRow

# 输入兼容：ExcelRow（pydantic）| ResidualBlock（dataclass）| 任何带
# (department_code, disease_icd10, month, indicator 字段) 的对象
BaselineInput = Union[ExcelRow, object]


def _row_get(row: BaselineInput, indicator: str):
    """统一读取 indicator 值；不抛错（None 表示 unobserved）。

    ExcelRow / 类 row 对象：直接 ``getattr(row, indicator, None)``。
    ResidualBlock：``observed`` 是单值的，``indicator`` 字段指明该值
    属于哪个指标；只有 ``row.indicator == indicator`` 才返回 ``observed``，
    否则返回 ``None``（unobserved）。
    """

    # ResidualBlock 的 indicator 字段指示本行的 observed 属于哪个指标
    if hasattr(row, "indicator") and hasattr(row, "observed"):
        # 形如 ResidualBlock：只有 indicator 匹配才返回 observed
        if getattr(row, "indicator", None) == indicator:
            return getattr(row, "observed", None)
        return None

    try:
        v = getattr(row, indicator, None)
    except Exception:  # noqa: BLE001
        return None
    return v


@dataclass
class BaselineMap:
    """rolling baseline 计算产物（带 policy_version 锁定 + 诊断）。"""

    values: dict[ResidualKey, float] = field(default_factory=dict)
    policy_version: Optional[str] = None
    window: int = 6
    # 诊断
    fallback_keys: set[ResidualKey] = field(default_factory=set)
    n_history_observations: int = 0
    n_global_fallback_observations: int = 0

    def get(self, key: ResidualKey) -> Optional[float]:
        return self.values.get(key)

    def to_dict(self) -> dict:
        # tuple key → sorted list（便于跨平台稳定 & 可哈希）
        sorted_items = [
            {"key": list(k), "baseline": v}
            for k, v in sorted(self.values.items(), key=lambda kv: kv[0])
        ]
        return {
            "values": sorted_items,
            "policy_version": self.policy_version,
            "window": self.window,
            "fallback_keys": [list(k) for k in sorted(self.fallback_keys)],
            "n_history_observations": self.n_history_observations,
            "n_global_fallback_observations": self.n_global_fallback_observations,
        }


def _prev_n_months(months_sorted: list[str], current: str, window: int) -> list[str]:
    """取 ``current`` 之前最多 ``window`` 个月（按字符串序；YYYY-MM 单调）。"""

    idx = months_sorted.index(current)
    if idx == 0:
        return []
    return months_sorted[max(0, idx - window) : idx]


def rolling_baseline(
    rows: Sequence[BaselineInput],
    *,
    indicators: Sequence[str],
    window: int = 6,
    policy_version: Optional[str] = None,
) -> BaselineMap:
    """滚动 baseline 计算。

    Parameters
    ----------
    rows
        一批 ``ExcelRow`` 或 ``ResidualBlock``；每行带
        ``(department_code, disease_icd10, month)`` 三元组 + 指标字段。
    indicators
        需要计算 baseline 的指标名列表（与 policy 对齐）。
    window
        滚动窗口月数（默认 6；与 ``loaders.build_problem.baseline_window`` 一致）。
    policy_version
        锁定键；写入结果供审计；不参与计算路径。

    Returns
    -------
    BaselineMap
        ``values[(dept, disease, month, indicator)]`` → 历史同期均值；
        ``fallback_keys`` 列出回退到全局均值的键。

    行为约束
    --------
    - 本期不参与自身 baseline；
    - 缺字段 (``observed is None``) 不参与均值；
    - 窗口内无历史观测 → 回退到 indicator 全局均值（仍按 unobserved 过滤）；
    - ``window < 1`` → 抛 ``ValueError``；
    - 空输入 → 空 ``values``。
    """

    if window < 1:
        raise ValueError(f"window 必须 >= 1，收到 {window}")

    # ---- 1. 按 (dept, disease) 分组，按 month 排序 ----
    groups: dict[tuple[str, str], list] = {}
    for r in rows:
        key = (r.department_code, r.disease_icd10, r.month)
        groups.setdefault(key, []).append(r)

    # 按 month 升序排（YYYY-MM 字符串序 = 时间序）
    sorted_group_keys = sorted(groups.keys(), key=lambda k: k[2])

    # ---- 2. 全局均值缓存（indicator → mean(observed, 跳过 None)） ----
    global_means: dict[str, Optional[float]] = {}
    global_counts: dict[str, int] = {}
    for ind in indicators:
        vals: list[float] = []
        for r in rows:
            v = _row_get(r, ind)
            if v is not None:
                vals.append(float(v))
        global_means[ind] = float(sum(vals) / len(vals)) if vals else None
        global_counts[ind] = len(vals)

    # ---- 3. 滚动计算 ----
    out: dict[ResidualKey, float] = {}
    fallback: set[ResidualKey] = set()
    n_history = 0

    for (dept, disease, month) in sorted_group_keys:
        prev_months = _prev_n_months(
            [k[2] for k in sorted_group_keys if k[0] == dept and k[1] == disease],
            month,
            window,
        )
        # 历史行索引：[(dept, disease, m)] → row
        history_index: dict[str, list] = {
            k[2]: groups[k] for k in sorted_group_keys if k[0] == dept and k[1] == disease
        }

        for ind in indicators:
            residual_key: ResidualKey = (dept, disease, month, ind)
            # 取前 window 个月的本 indicator 观测
            history_vals: list[float] = []
            for hm in prev_months:
                for r in history_index.get(hm, []):
                    v = _row_get(r, ind)
                    if v is not None:
                        history_vals.append(float(v))

            if history_vals:
                out[residual_key] = float(sum(history_vals) / len(history_vals))
                n_history += len(history_vals)
                continue

            # 窗口不足 → 回退全局均值
            gm = global_means.get(ind)
            if gm is not None:
                out[residual_key] = gm
                fallback.add(residual_key)

    return BaselineMap(
        values=out,
        policy_version=policy_version,
        window=window,
        fallback_keys=fallback,
        n_history_observations=n_history,
        n_global_fallback_observations=sum(global_counts.values()),
    )


__all__ = [
    "BaselineMap",
    "rolling_baseline",
    "BaselineInput",
]
