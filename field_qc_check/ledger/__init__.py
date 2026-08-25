"""append-only 整改台账。

核心职责（按 spec §4 权威数据源 / 状态生命周期 / 确认回写 / 安全审计）：

- ``hash.compute_problem_hash(problem)`` → sha256(canonical_json(problem))，
  与 dsl 层的 ``compute_problem_hash`` 等价；此处提供独立入口避免 dsl /
  ledger 双向依赖。
- ``store.save_run / get_run / list_runs``：每个 run 落盘到
  ``runs/<run_id>.json``；写过的 run 不可再次 save_run（append-only 防覆盖）。
- ``confirm.confirm / export``：状态机 proposed → confirmed → exported；
  reviewer 必填；非法跳转（confirmed → proposed、exported → proposed 等）报错。
- 优先级 priority 计数随残差一并落盘，供 dashboard / 月报摘要复用。

参考来源（仅作模式证据，禁写 README）：
- ``源仓库/generate_bundle_adjustment_tests.py`` 的状态机守卫
  测试模式：每个状态转移配独立断言。
"""

from __future__ import annotations

from field_qc_check.ledger.hash import (
    canonical_json,
    compute_problem_hash,
)
from field_qc_check.ledger.store import (
    RunRecord,
    RunStore,
    save_run,
    get_run,
    list_runs,
    record_residual_summary,
)
from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    LedgerStateError,
    ReviewerRequiredError,
    TRANSITIONS,
    TransitionAudit,
    confirm,
    export_run,
)

__all__ = [
    "canonical_json",
    "compute_problem_hash",
    "RunRecord",
    "RunStore",
    "save_run",
    "get_run",
    "list_runs",
    "record_residual_summary",
    "InvalidTransition",
    "LedgerStateError",
    "ImmutableRecordError",
    "ReviewerRequiredError",
    "TRANSITIONS",
    "TransitionAudit",
    "confirm",
    "export_run",
]
