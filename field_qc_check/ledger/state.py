"""ledger 状态机：proposed → confirmed → exported。

spec §4 状态生命周期 / 确认回写 / 安全审计三维落地：

- 合法状态集：``{"proposed", "confirmed", "exported"}``；
- 合法转移图：proposed → confirmed → exported；exported 为 terminal；
- 非法跳转（含 exported → 任何、confirmed → proposed、proposed → exported）
  抛 ``InvalidTransition``（同义于 ``LedgerStateError``，保留双名便于兼容）；
- reviewer 必填；缺失抛 ``ReviewerRequiredError``；
- 已 terminal 状态（exported）拒绝再写入，抛 ``ImmutableRecordError``；
- append-only：状态推进仅写 reviewer / state / timestamp，不动
  solver_result / residuals / snapshot 等 ledger 主内容（``save_run`` 守）。

``confirm`` / ``export_run`` / ``LEGAL_STATES`` / ``TRANSITIONS`` 均由本模块
作为唯一真源；``field_qc_check.ledger.confirm`` 为薄 re-export 层。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_bundle_adjustment_tests.py`` 的状态机守卫
  模式：每个状态转移配独立断言。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Union

from field_qc_check.ledger.store import RunRecord, RunStore


# ---------- 状态机常量 ----------
LEGAL_STATES: tuple[str, ...] = ("proposed", "confirmed", "exported")

# 合法转移图：current → 允许的 next 集合；exported 是 terminal，转移集空。
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "proposed": ("confirmed",),
    "confirmed": ("exported",),
    "exported": (),  # terminal
}

# Terminal 状态集：进入这些状态后任何推进都被拒绝（append-only 强化）。
IMMUTABLE_TERMINAL_STATES: frozenset[str] = frozenset({"exported"})


# ---------- 自定义异常 ----------
class InvalidTransition(RuntimeError):
    """非法状态跳转（``current → target`` 不在 TRANSITIONS 集内）。"""


class LedgerStateError(RuntimeError):
    """非法状态跳转（``InvalidTransition`` 的旧名 alias，保留兼容）。"""


class ImmutableRecordError(RuntimeError):
    """已 terminal 状态（exported）记录拒绝变更。"""


class ReviewerRequiredError(ValueError):
    """confirm/export 缺 reviewer。"""


# 兼容别名：历史 ``confirm.py`` 模块已暴露 LedgerStateError 名称
LedgerStateError = InvalidTransition  # type: ignore[assignment,misc]


# ---------- 内部工具 ----------
def _utc_now_iso() -> str:
    """UTC ISO8601，秒精度，Z 后缀。"""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _require_reviewer(reviewer: object) -> str:
    """reviewer 必填：None / 空白字符串 → ReviewerRequiredError。"""

    if reviewer is None:
        raise ReviewerRequiredError("reviewer 必填（confirm / export 必须由人签字）")
    s = str(reviewer).strip()
    if not s:
        raise ReviewerRequiredError("reviewer 必填（confirm / export 必须由人签字）")
    return s


def _ensure_can_transition(current: str, target: str) -> None:
    """状态机守卫：current 合法 + terminal 拦截 + 转移白名单校验。"""

    if current not in LEGAL_STATES:
        raise InvalidTransition(f"未知状态：{current}")
    if current == "exported":
        raise ImmutableRecordError(
            f"run 已 exported（terminal），禁止再推进：current={current}, target={target}"
        )
    allowed = TRANSITIONS.get(current, ())
    if target not in allowed:
        raise InvalidTransition(
            f"非法状态转移：current={current} → target={target}（合法：{allowed}）"
        )


def _resolve_store(runs_dir_or_store: Union[str, Path, RunStore]) -> RunStore:
    """接受路径或已有 RunStore 实例，统一返回 RunStore。"""

    return runs_dir_or_store if isinstance(runs_dir_or_store, RunStore) else RunStore(runs_dir_or_store)


# ---------- 主入口 ----------
def confirm(
    runs_dir_or_store: Union[str, Path, RunStore],
    run_id: str,
    reviewer: object,
) -> RunRecord:
    """proposed → confirmed。reviewer 必填，写入 reviewer + confirm_at。"""

    reviewer_clean = _require_reviewer(reviewer)
    store = _resolve_store(runs_dir_or_store)
    record = store.get(run_id)
    _ensure_can_transition(record.state, "confirmed")

    confirm_at = _utc_now_iso()
    return store.update_mutable_fields(
        run_id,
        reviewer=reviewer_clean,
        state="confirmed",
        confirmed_at=confirm_at,
        exported_at=record.exported_at,  # 保持 None / 已有值
    )


def export_run(
    runs_dir_or_store: Union[str, Path, RunStore],
    run_id: str,
    reviewer: object,
) -> RunRecord:
    """confirmed → exported。必须先 confirm（confirmed_at 已落盘）。"""

    reviewer_clean = _require_reviewer(reviewer)
    store = _resolve_store(runs_dir_or_store)
    record = store.get(run_id)
    _ensure_can_transition(record.state, "exported")
    if record.confirmed_at is None:
        raise InvalidTransition(
            f"export 前必须先 confirm（confirmed_at 为空）：run_id={run_id}"
        )

    exported_at = _utc_now_iso()
    return store.update_mutable_fields(
        run_id,
        reviewer=reviewer_clean,
        state="exported",
        confirmed_at=record.confirmed_at,
        exported_at=exported_at,
    )


# ---------- 防御性 helper ----------
@dataclass
class TransitionAudit:
    """状态机可观测审计记录。"""

    run_id: str
    from_state: str
    to_state: str
    reviewer: str
    at: str

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "reviewer": self.reviewer,
            "at": self.at,
        }


__all__ = [
    "LEGAL_STATES",
    "TRANSITIONS",
    "IMMUTABLE_TERMINAL_STATES",
    "InvalidTransition",
    "LedgerStateError",
    "ImmutableRecordError",
    "ReviewerRequiredError",
    "TransitionAudit",
    "confirm",
    "export_run",
]