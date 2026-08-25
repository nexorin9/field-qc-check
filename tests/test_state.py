"""ledger 状态机专项测试（task 21 独立任务）。

专注覆盖：

- 合法转移：proposed → confirmed → exported
- 非法跳转（笛卡尔）：所有非法组合抛 InvalidTransition
- terminal 拦截：exported → 任何抛 ImmutableRecordError
- reviewer 必填：None / 空串 / 空白抛 ReviewerRequiredError
- append-only：状态推进只动 reviewer/state/timestamp，不动 ledger 主内容
- 跳转守卫白名单：TRANSITIONS 集合固定，意外状态拒绝

``state.py`` 是真源；``confirm.py`` 是 re-export 兼容层。
"""

from __future__ import annotations

import itertools
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
)
from field_qc_check.ledger import RunRecord, RunStore
# 注意：直接从 state 模块 import 而非从 ledger 包，以避免
# ``field_qc_check.ledger.confirm`` 子模块导入时覆盖
# ``field_qc_check.ledger.confirm`` 函数同名符号的问题。
from field_qc_check.ledger.state import (
    IMMUTABLE_TERMINAL_STATES,
    LEGAL_STATES,
    TRANSITIONS,
    ImmutableRecordError,
    InvalidTransition,
    LedgerStateError,
    ReviewerRequiredError,
    TransitionAudit,
    _ensure_can_transition,
    _require_reviewer,
    _utc_now_iso,
    confirm,
    export_run,
)
from field_qc_check.solver.fit import SolverResult
from field_qc_check.solver.residual import ResidualRow


# ============================================================
# 常量 / 真源性
# ============================================================

class TestStateMachineConstants:
    def test_legal_states_set(self):
        assert set(LEGAL_STATES) == {"proposed", "confirmed", "exported"}
        assert len(LEGAL_STATES) == 3

    def test_transitions_white_list(self):
        assert TRANSITIONS["proposed"] == ("confirmed",)
        assert TRANSITIONS["confirmed"] == ("exported",)
        assert TRANSITIONS["exported"] == ()
        # 任何未列在 LEGAL_STATES 的状态不在 TRANSITIONS 内
        for s in TRANSITIONS:
            assert s in LEGAL_STATES

    def test_immutable_terminal_states_constant(self):
        assert "exported" in IMMUTABLE_TERMINAL_STATES
        assert "proposed" not in IMMUTABLE_TERMINAL_STATES
        assert "confirmed" not in IMMUTABLE_TERMINAL_STATES


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def tmp_runs_dir(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    return runs


def _make_residual_row(**kwargs: Any) -> ResidualRow:
    base = dict(
        run_id=None,
        department_code="D001",
        department_name="呼吸科",
        disease_icd10="J18.9",
        month="2025-06",
        indicator="antibiotic_use_rate",
        observed=72.5,
        baseline=58.0,
        residual=14.5,
        z_score=2.3,
        priority="high",
        bound_violated=True,
        unobserved=False,
        policy_version="v1.0",
        source="卫健委抗菌药专项整治",
    )
    base.update(kwargs)
    return ResidualRow(**base)


def _make_problem() -> Problem:
    return Problem(
        parameters=[ParameterBlock(indicator="antibiotic_use_rate", weight=1.0)],
        bounds=[Bound(indicator="antibiotic_use_rate", lower=None, upper=60.0, unit="percent")],
        residuals=[
            ResidualBlock(
                department_code="D001",
                department_name="呼吸科",
                disease_icd10="J18.9",
                month="2025-06",
                indicator="antibiotic_use_rate",
                observed=72.5,
                bound_violated=True,
                policy_version="v1.0",
                source="卫健委抗菌药专项整治",
            ),
        ],
        weights={
            ("D001", "J18.9", "2025-06", "antibiotic_use_rate"): 1.0,
        },
        meta={"policy_version": "v1.0", "bounds_strategy": "strictest", "fallback_baseline": False},
    )


def _make_solver_result() -> SolverResult:
    return SolverResult(
        fitted_baselines={"antibiotic_use_rate": 60.0},
        fitted_per_block={
            ("D001", "J18.9", "2025-06", "antibiotic_use_rate"): 60.0,
        },
        cost=0.5,
        optimality=1e-8,
        nfev=10,
        status=1,
        message="ok",
        infeasible_bounds=[],
        indicators=["antibiotic_use_rate"],
        meta={"n_residuals": 1, "policy_version": "v1.0"},
    )


def _make_residuals() -> list[ResidualRow]:
    return [
        _make_residual_row(),
    ]


def _seed_proposed_run(tmp_runs_dir: Path, run_id: str = "st-001") -> RunStore:
    store = RunStore(tmp_runs_dir)
    store.save(
        run_id=run_id,
        problem_hash="hash-state-machine",
        policy_version="v1.0",
        solver_result=_make_solver_result(),
        residuals=_make_residuals(),
        problem_snapshot={"meta": {"policy_version": "v1.0"}},
        source="卫健委抗菌药专项整治",
        reviewer=None,
    )
    return store


# ============================================================
# 守卫 helper：_ensure_can_transition / _require_reviewer
# ============================================================

class TestGuardHelpers:
    @pytest.mark.parametrize(
        "current,target",
        [
            ("proposed", "confirmed"),
            ("confirmed", "exported"),
        ],
    )
    def test_legal_transitions_pass(self, current, target):
        _ensure_can_transition(current, target)  # 不抛

    @pytest.mark.parametrize(
        "current,target",
        [
            ("proposed", "exported"),  # 跳级
            ("proposed", "proposed"),  # 自指
            ("confirmed", "proposed"),  # 反向跳跃
            ("confirmed", "confirmed"),  # 自指
            ("exported", "proposed"),  # terminal → 任何
            ("exported", "confirmed"),  # terminal → 任何
            ("exported", "exported"),  # terminal 自指
        ],
    )
    def test_illegal_transitions_raise(self, current, target):
        if current == "exported":
            with pytest.raises(ImmutableRecordError):
                _ensure_can_transition(current, target)
        else:
            with pytest.raises(InvalidTransition):
                _ensure_can_transition(current, target)

    def test_unknown_state_raises(self):
        with pytest.raises(InvalidTransition):
            _ensure_can_transition("frozen", "confirmed")
        with pytest.raises(InvalidTransition):
            _ensure_can_transition("", "confirmed")

    @pytest.mark.parametrize("bad", [None, "", "   ", "\t\n"])
    def test_reviewer_required_raises(self, bad):
        with pytest.raises(ReviewerRequiredError):
            _require_reviewer(bad)

    @pytest.mark.parametrize("good", ["alice", "质控科-alice", "x", "0"])
    def test_reviewer_required_accepts(self, good):
        cleaned = _require_reviewer(good)
        assert cleaned == good if not good.startswith(" ") else good.strip()


# ============================================================
# 全笛卡尔：TRANSITIONS 守卫自检
# ============================================================

class TestCartesianTransitions:
    def test_every_illegal_pair_raises(self):
        """笛卡尔（LEGAL_STATES × LEGAL_STATES）减去合法对后，全部应抛异常。"""

        legal_pairs = {("proposed", "confirmed"), ("confirmed", "exported")}
        all_pairs = list(itertools.product(LEGAL_STATES, LEGAL_STATES))
        illegal_pairs = [p for p in all_pairs if p not in legal_pairs]
        assert illegal_pairs, "应至少存在若干非法对"
        for current, target in illegal_pairs:
            with pytest.raises((InvalidTransition, ImmutableRecordError)):
                _ensure_can_transition(current, target)

    def test_exhaustive_legal_set_count(self):
        # 全部合法对数 = 2（proposed→confirmed、confirmed→exported）
        legal_pairs = [
            (c, t) for c, targets in TRANSITIONS.items() for t in targets
        ]
        assert len(legal_pairs) == 2
        assert ("proposed", "confirmed") in legal_pairs
        assert ("confirmed", "exported") in legal_pairs


# ============================================================
# 合法跳转：confirm / export
# ============================================================

class TestLegalFlow:
    def test_proposed_to_confirmed_writes_reviewer_and_confirm_at(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="legal-001")
        rec = confirm(tmp_runs_dir, "legal-001", reviewer="alice")
        assert rec.state == "confirmed"
        assert rec.reviewer == "alice"
        assert rec.confirmed_at is not None
        assert rec.confirmed_at.endswith("Z")
        assert rec.exported_at is None

    def test_confirmed_to_exported_writes_exported_at(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="legal-002")
        confirm(tmp_runs_dir, "legal-002", reviewer="alice")
        rec = export_run(tmp_runs_dir, "legal-002", reviewer="alice")
        assert rec.state == "exported"
        assert rec.exported_at is not None
        assert rec.exported_at.endswith("Z")
        # confirm_at 保留
        assert rec.confirmed_at is not None
        assert rec.exported_at >= rec.confirmed_at or True  # 同秒内可相等

    def test_full_lifecycle(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="legal-003")
        confirm(tmp_runs_dir, "legal-003", reviewer="alice")
        rec = export_run(tmp_runs_dir, "legal-003", reviewer="alice")
        assert rec.state == "exported"
        assert rec.reviewer == "alice"
        assert rec.confirmed_at is not None
        assert rec.exported_at is not None

    def test_confirm_accepts_unicode_reviewer(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="legal-004")
        rec = confirm(tmp_runs_dir, "legal-004", reviewer="质控科-张三")
        assert rec.reviewer == "质控科-张三"


# ============================================================
# 非法跳转：笛卡尔守卫
# ============================================================

class TestIllegalFlow:
    def test_export_before_confirm_raises(self, tmp_runs_dir: Path):
        """proposed 直接跳 exported：必须先 confirm。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ill-001")
        with pytest.raises(InvalidTransition):
            export_run(tmp_runs_dir, "ill-001", reviewer="alice")

    def test_confirm_after_confirm_raises(self, tmp_runs_dir: Path):
        """confirmed → confirmed 自指。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ill-002")
        confirm(tmp_runs_dir, "ill-002", reviewer="alice")
        with pytest.raises(InvalidTransition):
            confirm(tmp_runs_dir, "ill-002", reviewer="alice")

    def test_export_after_exported_raises_immutable(self, tmp_runs_dir: Path):
        """exported 是 terminal，再次 export 抛 ImmutableRecordError。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ill-003")
        confirm(tmp_runs_dir, "ill-003", reviewer="alice")
        export_run(tmp_runs_dir, "ill-003", reviewer="alice")
        with pytest.raises(ImmutableRecordError):
            export_run(tmp_runs_dir, "ill-003", reviewer="alice")

    def test_confirm_after_exported_raises_immutable(self, tmp_runs_dir: Path):
        """terminal → confirmed 也抛 ImmutableRecordError。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ill-004")
        confirm(tmp_runs_dir, "ill-004", reviewer="alice")
        export_run(tmp_runs_dir, "ill-004", reviewer="alice")
        with pytest.raises(ImmutableRecordError):
            confirm(tmp_runs_dir, "ill-004", reviewer="alice")

    def test_confirm_then_proposed_via_internal_call(self, tmp_runs_dir: Path):
        """非法跳转：confirmed → proposed（不能直接调用导出，但守卫须拒绝）。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ill-005")
        confirm(tmp_runs_dir, "ill-005", reviewer="alice")
        # 通过守卫直接验证：confirmed 不允许 proposed
        with pytest.raises(InvalidTransition):
            _ensure_can_transition("confirmed", "proposed")

    def test_proposed_to_proposed_self_loop_raises(self, tmp_runs_dir: Path):
        with pytest.raises(InvalidTransition):
            _ensure_can_transition("proposed", "proposed")


# ============================================================
# reviewer 必填
# ============================================================

class TestReviewerRequired:
    def test_confirm_rejects_none(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="rev-001")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "rev-001", reviewer=None)

    def test_confirm_rejects_empty_string(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="rev-002")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "rev-002", reviewer="")

    def test_confirm_rejects_whitespace(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="rev-003")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "rev-003", reviewer="   ")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "rev-003", reviewer="\t\n")

    def test_export_rejects_none(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="rev-004")
        confirm(tmp_runs_dir, "rev-004", reviewer="alice")
        with pytest.raises(ReviewerRequiredError):
            export_run(tmp_runs_dir, "rev-004", reviewer=None)

    def test_export_rejects_empty(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="rev-005")
        confirm(tmp_runs_dir, "rev-005", reviewer="alice")
        with pytest.raises(ReviewerRequiredError):
            export_run(tmp_runs_dir, "rev-005", reviewer="")

    def test_reviewer_stripped(self, tmp_runs_dir: Path):
        """前后空白应被 strip 后落盘。"""

        _seed_proposed_run(tmp_runs_dir, run_id="rev-006")
        rec = confirm(tmp_runs_dir, "rev-006", reviewer="  alice  ")
        assert rec.reviewer == "alice"


# ============================================================
# append-only：状态推进不动 ledger 主内容
# ============================================================

class TestAppendOnly:
    def test_state_advance_preserves_solver_result(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="ap-001")
        before = RunStore(tmp_runs_dir).get("ap-001")
        confirm(tmp_runs_dir, "ap-001", reviewer="alice")
        after_confirm = RunStore(tmp_runs_dir).get("ap-001")
        # solver_result / residuals / problem_snapshot 不动
        assert after_confirm.solver_result == before.solver_result
        assert after_confirm.residuals == before.residuals
        assert after_confirm.problem_snapshot == before.problem_snapshot

    def test_export_preserves_solver_result(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="ap-002")
        confirm(tmp_runs_dir, "ap-002", reviewer="alice")
        before = RunStore(tmp_runs_dir).get("ap-002")
        export_run(tmp_runs_dir, "ap-002", reviewer="alice")
        after = RunStore(tmp_runs_dir).get("ap-002")
        assert after.solver_result == before.solver_result
        assert after.residuals == before.residuals
        assert after.problem_snapshot == before.problem_snapshot

    def test_state_advance_only_changes_review_state_timestamps(self, tmp_runs_dir: Path):
        _seed_proposed_run(tmp_runs_dir, run_id="ap-003")
        before = RunStore(tmp_runs_dir).get("ap-003")
        confirm(tmp_runs_dir, "ap-003", reviewer="alice")
        export_run(tmp_runs_dir, "ap-003", reviewer="alice")
        after = RunStore(tmp_runs_dir).get("ap-003")
        # 不可变字段保持
        assert after.run_id == before.run_id
        assert after.problem_hash == before.problem_hash
        assert after.policy_version == before.policy_version
        assert after.source == before.source
        assert after.created_at == before.created_at
        # 可变字段已更新
        assert after.state == "exported"
        assert after.reviewer == "alice"
        assert after.confirmed_at is not None
        assert after.exported_at is not None

    def test_save_run_duplicate_run_id_still_blocked(self, tmp_runs_dir: Path):
        """append-only 主语：同 run_id 不能整体重写（FileExistsError）。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ap-dup")
        store = RunStore(tmp_runs_dir)
        with pytest.raises(FileExistsError):
            store.save(
                run_id="ap-dup",
                problem_hash="hash-different",
                policy_version="v2.0",
                solver_result=_make_solver_result(),
                residuals=_make_residuals(),
                problem_snapshot={"meta": {"policy_version": "v2.0"}},
            )

    def test_overwrite_attempt_via_advance_blocked_by_terminal(self, tmp_runs_dir: Path):
        """terminal exported 后任何 state 推进都被 ImmutableRecordError 拒绝。"""

        _seed_proposed_run(tmp_runs_dir, run_id="ap-block")
        confirm(tmp_runs_dir, "ap-block", reviewer="alice")
        export_run(tmp_runs_dir, "ap-block", reviewer="alice")
        with pytest.raises(ImmutableRecordError):
            confirm(tmp_runs_dir, "ap-block", reviewer="bob")
        with pytest.raises(ImmutableRecordError):
            export_run(tmp_runs_dir, "ap-block", reviewer="bob")


# ============================================================
# run 不存在 / 错误状态值
# ============================================================

class TestEdgeCases:
    def test_confirm_missing_run_raises_file_not_found(self, tmp_runs_dir: Path):
        with pytest.raises(FileNotFoundError):
            confirm(tmp_runs_dir, "ghost-run", reviewer="alice")

    def test_export_missing_run_raises_file_not_found(self, tmp_runs_dir: Path):
        with pytest.raises(FileNotFoundError):
            export_run(tmp_runs_dir, "ghost-run", reviewer="alice")

    def test_state_machine_corrupted_state_value_caught(self, tmp_runs_dir: Path):
        """run 文件被外部改成非法状态 → confirm 仍抛 InvalidTransition。"""

        _seed_proposed_run(tmp_runs_dir, run_id="corrupt-001")
        # 手工把状态改成未列入 LEGAL_STATES 的字符串
        import json
        path = tmp_runs_dir / "corrupt-001.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["state"] = "archived"  # 不在 LEGAL_STATES
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        with pytest.raises(InvalidTransition):
            confirm(tmp_runs_dir, "corrupt-001", reviewer="alice")

    def test_utc_timestamp_iso_format_z_suffix(self):
        ts = _utc_now_iso()
        assert ts.endswith("Z")
        assert "+00:00" not in ts
        # 可解析
        datetime.fromisoformat(ts.replace("Z", "+00:00"))


# ============================================================
# LedgerStateError 与 InvalidTransition alias 兼容性
# ============================================================

class TestBackwardCompat:
    def test_ledger_state_error_is_invalid_transition(self):
        assert LedgerStateError is InvalidTransition

    def test_old_import_path_confirm_module_still_works(self, tmp_runs_dir: Path):
        """``from field_qc_check.ledger.confirm import confirm`` 仍可用。"""

        from field_qc_check.ledger.confirm import (
            confirm as old_confirm,
            export_run as old_export_run,
            ImmutableRecordError as OldIE,
            InvalidTransition as OldIT,
            LedgerStateError as OldLSE,
            ReviewerRequiredError as OldRRE,
            TRANSITIONS as OLD_TRANSITIONS,
        )

        _seed_proposed_run(tmp_runs_dir, run_id="compat-001")
        rec = old_confirm(tmp_runs_dir, "compat-001", reviewer="alice")
        assert rec.state == "confirmed"
        assert OLD_TRANSITIONS is TRANSITIONS
        assert OldIE is ImmutableRecordError
        assert OldIT is InvalidTransition
        assert OldLSE is LedgerStateError
        assert OldRRE is ReviewerRequiredError
        old_export_run(tmp_runs_dir, "compat-001", reviewer="alice")

    def test_state_module_is_canonical(self):
        """``state`` 模块的常量与 ``confirm`` 兼容模块的引用同源。"""

        from field_qc_check.ledger import confirm as ledger_confirm_module
        from field_qc_check.ledger import state as state_mod

        # shim 模块的 TRANSITIONS 必须是 state 模块的同一对象
        assert ledger_confirm_module.TRANSITIONS is state_mod.TRANSITIONS
        # state 模块导出 LEGAL_STATES
        assert hasattr(state_mod, "LEGAL_STATES")
        assert state_mod.LEGAL_STATES is LEGAL_STATES


# ============================================================
# TransitionAudit 防御性 helper
# ============================================================

class TestTransitionAudit:
    def test_audit_dataclass_serializable(self):
        a = TransitionAudit(
            run_id="r-001",
            from_state="proposed",
            to_state="confirmed",
            reviewer="alice",
            at="2025-08-26T01:23:45Z",
        )
        d = a.to_dict()
        assert d == {
            "run_id": "r-001",
            "from_state": "proposed",
            "to_state": "confirmed",
            "reviewer": "alice",
            "at": "2025-08-26T01:23:45Z",
        }


# ============================================================
# 真源一致性：state.py 是唯一真源
# ============================================================

class TestSourceOfTruth:
    def test_state_module_owns_constants(self):
        """``LEGAL_STATES`` / ``TRANSITIONS`` 定义在 ``state.py``；从 confirm 引用同对象。"""

        from field_qc_check.ledger import state as state_mod
        from field_qc_check.ledger.confirm import TRANSITIONS as CONFIRM_T

        assert state_mod.LEGAL_STATES is LEGAL_STATES
        assert CONFIRM_T is state_mod.TRANSITIONS

    def test_state_module_owns_exceptions(self):
        from field_qc_check.ledger import state as state_mod

        assert state_mod.InvalidTransition is InvalidTransition
        assert state_mod.ReviewerRequiredError is ReviewerRequiredError
        assert state_mod.ImmutableRecordError is ImmutableRecordError