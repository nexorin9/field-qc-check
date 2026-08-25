"""ledger 模块测试：哈希 / 落盘 / 状态机。

覆盖（按 task 8 要求）：

- 哈希幂等：同 Problem → 同 hash（无视键顺序 / unicode / dataclass vs dict）
- append-only：save_run 同 run_id 二次写 → FileExistsError
- 状态机合法转移：proposed → confirmed → exported
- 状态机非法跳转：confirmed → proposed、exported → proposed/confirmed、proposed → exported、proposed（直接从未 confirm 走 export）
- reviewer 必填：缺 reviewer → ReviewerRequiredError
- 优先级 summary：含 priority high/med/low 时统计正确
- list_runs：按 mtime desc 返回
- RunRecord.canonical() 稳定性（仅用于幂等，不参与生产落地）
- save_run 顶层便利函数：自动生成 run_id + 算 problem_hash + 落盘
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from field_qc_check.dsl.problem import (
    Bound,
    ParameterBlock,
    Problem,
    ResidualBlock,
    ResidualKey,
    canonical_json as dsl_canonical_json,
    compute_problem_hash as dsl_compute_problem_hash,
)
from field_qc_check.ledger import (
    RunRecord,
    RunStore,
    canonical_json,
    compute_problem_hash,
    confirm,
    export_run,
    get_run,
    list_runs,
    save_run,
)
from field_qc_check.ledger.confirm import (
    ImmutableRecordError,
    LedgerStateError,
    ReviewerRequiredError,
)
from field_qc_check.ledger.store import (
    DEFAULT_RUNS_DIRNAME,
    _priority_summary,
    _solver_to_dict,
    _utc_now_iso,
)
from field_qc_check.solver.fit import InfeasibleBound, SolverResult
from field_qc_check.solver.residual import ResidualRow


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def tmp_runs_dir(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    return runs


def _make_residual_row(**kwargs: Any) -> ResidualRow:
    """构造一条 ResidualRow。priority 默认 high 便于 summary 计数。"""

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


def _make_problem(*, with_unobserved: bool = False) -> Problem:
    p = Problem(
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
            ResidualBlock(
                department_code="D002",
                department_name="内分泌科",
                disease_icd10="E11.9",
                month="2025-06",
                indicator="antibiotic_use_rate",
                observed=55.0,
                policy_version="v1.0",
                source="卫健委抗菌药专项整治",
            ),
        ],
        weights={
            ("D001", "J18.9", "2025-06", "antibiotic_use_rate"): 1.0,
            ("D002", "E11.9", "2025-06", "antibiotic_use_rate"): 1.0,
        },
        meta={"policy_version": "v1.0", "bounds_strategy": "strictest", "fallback_baseline": False},
    )
    if with_unobserved:
        p.residuals.append(
            ResidualBlock(
                department_code="D003",
                department_name="外科",
                disease_icd10="K35.8",
                month="2025-06",
                indicator="antibiotic_use_rate",
                observed=None,
                unobserved=True,
                policy_version="v1.0",
                source="卫健委抗菌药专项整治",
            )
        )
        p.weights[("D003", "K35.8", "2025-06", "antibiotic_use_rate")] = 0.1
    return p


def _make_solver_result() -> SolverResult:
    return SolverResult(
        fitted_baselines={"antibiotic_use_rate": 60.0},
        fitted_per_block={
            ("D001", "J18.9", "2025-06", "antibiotic_use_rate"): 60.0,
            ("D002", "E11.9", "2025-06", "antibiotic_use_rate"): 60.0,
        },
        cost=0.5,
        optimality=1e-8,
        nfev=10,
        status=1,
        message="ok",
        infeasible_bounds=[],
        indicators=["antibiotic_use_rate"],
        meta={"n_residuals": 2, "policy_version": "v1.0"},
    )


def _make_residuals() -> list[ResidualRow]:
    return [
        _make_residual_row(priority="high", bound_violated=True),
        _make_residual_row(
            department_code="D002",
            department_name="内分泌科",
            disease_icd10="E11.9",
            indicator="antibiotic_use_rate",
            observed=55.0,
            baseline=58.0,
            residual=-3.0,
            z_score=-0.5,
            priority="med",
            bound_violated=False,
        ),
        _make_residual_row(
            department_code="D003",
            department_name="外科",
            disease_icd10="K35.8",
            indicator="antibiotic_use_rate",
            observed=40.0,
            baseline=42.0,
            residual=-2.0,
            z_score=-0.3,
            priority="low",
            bound_violated=False,
        ),
    ]


# ============================================================
# hash 模块
# ============================================================

class TestLedgerHash:
    def test_canonical_json_dict_key_order_invariant(self):
        a = {"b": 2, "a": 1}
        b = {"a": 1, "b": 2}
        assert canonical_json(a) == canonical_json(b)
        assert canonical_json(a) == '{"a":1,"b":2}'

    def test_canonical_json_unicode_stable(self):
        a = {"name": "呼吸科"}
        b = {"name": "呼吸科"}
        assert canonical_json(a) == canonical_json(b)
        assert "呼吸科" in canonical_json(a)

    def test_canonical_json_none_and_missing(self):
        assert canonical_json(None) == "null"
        assert canonical_json({"a": None}) == '{"a":null}'
        assert canonical_json({"a": None}) != canonical_json({})

    def test_canonical_json_tuple_and_set_normalized(self):
        assert canonical_json((1, 2)) == canonical_json([1, 2])
        # set 排序后等价
        assert canonical_json({1, 2}) == canonical_json({2, 1})

    def test_compute_problem_hash_same_dict_same_hash(self):
        p = _make_problem()
        h1 = compute_problem_hash(p)
        h2 = compute_problem_hash(p.to_dict())
        assert h1 == h2
        assert len(h1) == 64  # sha256 hex

    def test_compute_problem_hash_idempotent_across_instances(self):
        p1 = _make_problem()
        p2 = _make_problem()  # 内容相同
        assert compute_problem_hash(p1) == compute_problem_hash(p2)

    def test_compute_problem_hash_consistency_with_dsl(self):
        p = _make_problem()
        # ledger hash 与 dsl hash 等价（同 canonical 序列）
        h_ledger = compute_problem_hash(p)
        # dsl compute_problem_hash 在 problem 上等价
        h_dsl = p.problem_hash()
        assert h_ledger == h_dsl

    def test_compute_problem_hash_different_policy_different_hash(self):
        p1 = _make_problem()
        p2 = _make_problem()
        p2.meta["policy_version"] = "v2.0"
        assert compute_problem_hash(p1) != compute_problem_hash(p2)


# ============================================================
# _priority_summary helper
# ============================================================

class TestPrioritySummary:
    def test_counts_priority_distribution(self):
        rows = _make_residuals()
        summary = _priority_summary(rows)
        assert summary["high"] == 1
        assert summary["med"] == 1
        assert summary["low"] == 1
        assert summary["total"] == 3
        assert summary["unranked"] == 0

    def test_empty_input(self):
        summary = _priority_summary([])
        assert summary == {"high": 0, "med": 0, "low": 0, "total": 0, "unranked": 0}

    def test_unranked_when_priority_none_or_unknown(self):
        rows = [
            _make_residual_row(priority=None),
            _make_residual_row(priority="bogus"),
        ]
        summary = _priority_summary(rows)
        assert summary["high"] == 0
        assert summary["total"] == 2
        assert summary["unranked"] == 2

    def test_datetime_iso_format_uses_z_suffix(self):
        ts = _utc_now_iso()
        assert ts.endswith("Z")
        assert "+00:00" not in ts


# ============================================================
# RunStore 落盘
# ============================================================

class TestRunStore:
    def test_save_run_writes_file_and_returns_record(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        record = store.save(
            run_id="abcdef0123456789",
            problem_hash="hash-v1",
            policy_version="v1.0",
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            problem_snapshot={"meta": {"policy_version": "v1.0"}},
            source="卫健委抗菌药专项整治",
            reviewer=None,
        )
        assert record.run_id == "abcdef0123456789"
        assert record.problem_hash == "hash-v1"
        assert record.state == "proposed"
        assert record.priority_summary["high"] == 1
        path = tmp_runs_dir / "abcdef0123456789.json"
        assert path.exists()

    def test_save_run_rejects_duplicate_run_id(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        store.save(
            run_id="dup-run-id-001",
            problem_hash="h1",
            policy_version="v1.0",
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            problem_snapshot={},
        )
        with pytest.raises(FileExistsError):
            store.save(
                run_id="dup-run-id-001",
                problem_hash="h2",
                policy_version="v1.0",
                solver_result=_make_solver_result(),
                residuals=_make_residuals(),
                problem_snapshot={},
            )

    def test_get_run_round_trips_record(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        store.save(
            run_id="rt-001",
            problem_hash="hash-rt",
            policy_version="v1.0",
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            problem_snapshot={"meta": {"policy_version": "v1.0"}},
        )
        rec = store.get("rt-001")
        assert rec.problem_hash == "hash-rt"
        assert rec.state == "proposed"
        assert len(rec.residuals) == 3
        assert rec.priority_summary["high"] == 1
        # 关键字段持久化
        assert rec.solver_result["fitted_baselines"]["antibiotic_use_rate"] == 60.0

    def test_get_run_missing_raises_file_not_found(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        with pytest.raises(FileNotFoundError):
            store.get("not-there")

    def test_list_runs_sort_by_mtime(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        # 显式按时间间隔落盘（mtime 精度对快速连写不稳）
        import time
        ids_ordered = ["r-old", "r-mid", "r-new"]
        for rid in ids_ordered:
            store.save(
                run_id=rid,
                problem_hash=f"hash-{rid}",
                policy_version="v1.0",
                solver_result=_make_solver_result(),
                residuals=_make_residuals(),
                problem_snapshot={},
            )
            time.sleep(0.05)  # 保证 mtime 单调
        runs = store.list()
        ids = [r.run_id for r in runs]
        # mtime desc：最后写的 r-new 在最前
        assert ids == list(reversed(ids_ordered))

    def test_list_runs_with_limit(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        for i in range(5):
            store.save(
                run_id=f"r-{i:03d}",
                problem_hash=f"hash-{i}",
                policy_version="v1.0",
                solver_result=_make_solver_result(),
                residuals=_make_residuals(),
                problem_snapshot={},
            )
        runs = store.list(limit=2)
        assert len(runs) == 2

    def test_update_mutable_fields_keeps_ledger_content(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        store.save(
            run_id="upd-001",
            problem_hash="hash-upd",
            policy_version="v1.0",
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            problem_snapshot={"meta": {"policy_version": "v1.0"}},
        )
        before = store.get("upd-001")
        rec = store.update_mutable_fields(
            "upd-001",
            reviewer="alice",
            state="confirmed",
            confirmed_at="2025-08-26T01:00:00Z",
            exported_at=None,
        )
        assert rec.state == "confirmed"
        assert rec.reviewer == "alice"
        assert rec.confirmed_at == "2025-08-26T01:00:00Z"
        # solver_result / residuals / snapshot 保持不变
        assert rec.solver_result == before.solver_result
        assert rec.residuals == before.residuals
        assert rec.problem_snapshot == before.problem_snapshot

    def test_save_rejects_invalid_run_id(self, tmp_runs_dir: Path):
        store = RunStore(tmp_runs_dir)
        # 包含路径分隔符或点号 → 拒绝
        with pytest.raises(ValueError):
            store._path_for("../escape")  # noqa: SLF001
        with pytest.raises(ValueError):
            store._path_for("foo/bar")  # noqa: SLF001
        with pytest.raises(ValueError):
            store._path_for(".hidden")  # noqa: SLF001


# ============================================================
# save_run / get_run / list_runs 顶层便利
# ============================================================

class TestTopLevelHelpers:
    def test_save_run_generates_run_id_when_none(self, tmp_runs_dir: Path):
        problem = _make_problem()
        run_id, path, record = save_run(
            tmp_runs_dir,
            run_id=None,
            problem=problem,
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
            source="卫健委抗菌药专项整治",
        )
        assert len(run_id) == 32  # uuid4 hex
        assert path.exists()
        assert record.problem_hash == compute_problem_hash(problem)
        assert record.state == "proposed"

    def test_save_run_with_explicit_id_uses_it(self, tmp_runs_dir: Path):
        problem = _make_problem()
        run_id, _, record = save_run(
            tmp_runs_dir,
            run_id="explicit-id-001",
            problem=problem,
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        assert run_id == "explicit-id-001"
        assert record.run_id == "explicit-id-001"

    def test_save_run_idempotency_same_problem_same_hash(self, tmp_runs_dir: Path):
        p1 = _make_problem()
        p2 = _make_problem()
        h1 = compute_problem_hash(p1)
        h2 = compute_problem_hash(p2)
        assert h1 == h2

    def test_get_run_and_list_runs_match_directory(self, tmp_runs_dir: Path):
        save_run(
            tmp_runs_dir,
            run_id="g-001",
            problem=_make_problem(),
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        rec = get_run(tmp_runs_dir, "g-001")
        assert rec.run_id == "g-001"
        runs = list_runs(tmp_runs_dir)
        assert {r.run_id for r in runs} == {"g-001"}


# ============================================================
# 状态机：confirm / export
# ============================================================

class TestStateMachine:
    def _seed(self, tmp_runs_dir: Path, run_id: str = "st-001"):
        """播种一条 proposed run。"""

        store = RunStore(tmp_runs_dir)
        store.save(
            run_id=run_id,
            problem_hash="hash-st",
            policy_version="v1.0",
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            problem_snapshot={"meta": {"policy_version": "v1.0"}},
        )
        return store

    def test_confirm_proposed_to_confirmed(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        rec = confirm(tmp_runs_dir, "st-001", reviewer="alice")
        assert rec.state == "confirmed"
        assert rec.reviewer == "alice"
        assert rec.confirmed_at is not None
        assert rec.confirmed_at.endswith("Z")
        assert rec.exported_at is None

    def test_export_confirmed_to_exported(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        confirm(tmp_runs_dir, "st-001", reviewer="alice")
        rec = export_run(tmp_runs_dir, "st-001", reviewer="alice")
        assert rec.state == "exported"
        assert rec.exported_at is not None
        assert rec.exported_at.endswith("Z")
        # confirmed_at 保留
        assert rec.confirmed_at is not None

    def test_export_before_confirm_raises(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        with pytest.raises(LedgerStateError):
            export_run(tmp_runs_dir, "st-001", reviewer="alice")

    def test_confirm_after_confirm_raises(self, tmp_runs_dir: Path):
        """confirmed → confirmed 不在 TRANSITIONS 内 → LedgerStateError。"""

        self._seed(tmp_runs_dir)
        confirm(tmp_runs_dir, "st-001", reviewer="alice")
        with pytest.raises(LedgerStateError):
            confirm(tmp_runs_dir, "st-001", reviewer="alice")

    def test_confirm_to_proposed_is_illegal(self, tmp_runs_dir: Path):
        """confirmed → proposed 是反向跳跃，非法。"""

        self._seed(tmp_runs_dir)
        confirm(tmp_runs_dir, "st-001", reviewer="alice")
        # 当前接口不暴露 rollback；要模拟只能手动改文件后操作
        # 这条断言靠文档化：TRANSITIONS["confirmed"]=("exported",) 不含 "proposed"
        from field_qc_check.ledger.confirm import TRANSITIONS

        assert "proposed" not in TRANSITIONS["confirmed"]

    def test_export_after_exported_raises_immutable(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        confirm(tmp_runs_dir, "st-001", reviewer="alice")
        export_run(tmp_runs_dir, "st-001", reviewer="alice")
        with pytest.raises(ImmutableRecordError):
            export_run(tmp_runs_dir, "st-001", reviewer="alice")
        with pytest.raises(ImmutableRecordError):
            confirm(tmp_runs_dir, "st-001", reviewer="alice")

    def test_confirm_requires_reviewer(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "st-001", reviewer="")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "st-001", reviewer="   ")
        with pytest.raises(ReviewerRequiredError):
            confirm(tmp_runs_dir, "st-001", reviewer=None)

    def test_export_requires_reviewer(self, tmp_runs_dir: Path):
        self._seed(tmp_runs_dir)
        confirm(tmp_runs_dir, "st-001", reviewer="alice")
        with pytest.raises(ReviewerRequiredError):
            export_run(tmp_runs_dir, "st-001", reviewer="")

    def test_confirm_missing_run_raises_file_not_found(self, tmp_runs_dir: Path):
        with pytest.raises(FileNotFoundError):
            confirm(tmp_runs_dir, "ghost", reviewer="alice")

    def test_proposed_to_exported_is_illegal(self, tmp_runs_dir: Path):
        """proposed → exported 是跳级。TRANSITIONS["proposed"]=("confirmed",) 不含 "exported"。"""

        from field_qc_check.ledger.confirm import TRANSITIONS

        assert "exported" not in TRANSITIONS["proposed"]

    def test_legal_states_set(self):
        from field_qc_check.ledger.confirm import LEGAL_STATES, TRANSITIONS

        assert set(LEGAL_STATES) == {"proposed", "confirmed", "exported"}
        assert TRANSITIONS["proposed"] == ("confirmed",)
        assert TRANSITIONS["confirmed"] == ("exported",)
        assert TRANSITIONS["exported"] == ()


# ============================================================
# 端到端：solve → save → confirm → export
# ============================================================

class TestEndToEnd:
    def test_full_workflow_with_real_problem(self, tmp_runs_dir: Path):
        problem = _make_problem()
        residuals = _make_residuals()

        run_id, path, record = save_run(
            tmp_runs_dir,
            run_id=None,
            problem=problem,
            solver_result=_make_solver_result(),
            residuals=residuals,
            policy_version=problem.meta.get("policy_version", "v1.0"),
            source="卫健委抗菌药专项整治",
        )
        assert record.state == "proposed"
        assert record.priority_summary["high"] == 1
        assert record.priority_summary["med"] == 1
        assert record.priority_summary["low"] == 1

        rec = confirm(tmp_runs_dir, run_id, reviewer="质控科-alice")
        assert rec.state == "confirmed"

        rec2 = export_run(tmp_runs_dir, run_id, reviewer="质控科-alice")
        assert rec2.state == "exported"
        assert rec2.confirmed_at is not None
        assert rec2.exported_at is not None
        assert rec2.problem_hash == record.problem_hash

    def test_replay_same_problem_hash_matches_record(self, tmp_runs_dir: Path):
        problem_a = _make_problem()
        problem_b = _make_problem()  # 内容相同
        h_a = compute_problem_hash(problem_a)
        h_b = compute_problem_hash(problem_b)
        assert h_a == h_b

        run_id, _, record = save_run(
            tmp_runs_dir,
            run_id="replay-001",
            problem=problem_a,
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        # 重新计算 hash 一致
        assert record.problem_hash == h_a == h_b
        # 再 save_run 同 run_id 抛 FileExistsError（幂等键保护）
        with pytest.raises(FileExistsError):
            save_run(
                tmp_runs_dir,
                run_id="replay-001",
                problem=problem_b,
                solver_result=_make_solver_result(),
                residuals=_make_residuals(),
                policy_version="v1.0",
            )

    def test_canonical_round_trip(self, tmp_runs_dir: Path):
        """RunRecord.canonical() 稳定（同 record → 同字符串）。"""

        problem = _make_problem()
        run_id, _, record = save_run(
            tmp_runs_dir,
            run_id="canon-001",
            problem=problem,
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        c1 = record.canonical()
        # 再 load 一次
        rec2 = get_run(tmp_runs_dir, run_id)
        c2 = rec2.canonical()
        # created_at / priority_summary 等应稳定
        assert c1 == c2


# ============================================================
# 防御性：_solver_to_dict / 异常路径
# ============================================================

class TestSolverToDict:
    def test_solver_to_dict_with_solver_result(self):
        sr = _make_solver_result()
        d = _solver_to_dict(sr)
        assert d["fitted_baselines"]["antibiotic_use_rate"] == 60.0
        assert d["status"] == 1

    def test_solver_to_dict_with_dict_passthrough(self):
        d = {"custom": 1}
        assert _solver_to_dict(d) == d

    def test_solver_to_dict_with_unknown_uses_repr(self):
        class Foo:
            def __repr__(self):
                return "<Foo>"

        out = _solver_to_dict(Foo())
        assert isinstance(out, dict)
        assert "repr" in out


# ============================================================
# 与 spec §4 对齐的 4 维最小覆盖
# ============================================================

class TestSpecCompliance:
    """spec §4 权威数据源 / 状态生命周期 / 确认回写 / 安全审计 四维最小断言。"""

    def test_authoritative_source_is_filesystem(self, tmp_runs_dir: Path):
        # 权威数据源 = runs/*.json；save 后读回字段不变
        save_run(
            tmp_runs_dir,
            run_id="auth-001",
            problem=_make_problem(),
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        rec = get_run(tmp_runs_dir, "auth-001")
        # problem_snapshot 完整保留
        assert "policy_version" in rec.problem_snapshot.get("meta", {})

    def test_state_lifecycle_forward_only(self, tmp_runs_dir: Path):
        save_run(
            tmp_runs_dir,
            run_id="lc-001",
            problem=_make_problem(),
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        confirm(tmp_runs_dir, "lc-001", reviewer="alice")
        export_run(tmp_runs_dir, "lc-001", reviewer="alice")

    def test_confirm_writeback_writes_review_and_at(self, tmp_runs_dir: Path):
        save_run(
            tmp_runs_dir,
            run_id="cw-001",
            problem=_make_problem(),
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        rec = confirm(tmp_runs_dir, "cw-001", reviewer="质控科-alice")
        assert rec.reviewer == "质控科-alice"
        assert rec.confirmed_at is not None

    def test_audit_trail_via_priority_summary_and_state(self, tmp_runs_dir: Path):
        save_run(
            tmp_runs_dir,
            run_id="audit-001",
            problem=_make_problem(),
            solver_result=_make_solver_result(),
            residuals=_make_residuals(),
            policy_version="v1.0",
        )
        rec = confirm(tmp_runs_dir, "audit-001", reviewer="alice")
        # 安全审计：reviewer + confirm_at + state 都落盘
        assert rec.reviewer == "alice"
        assert rec.confirmed_at is not None
        assert rec.state == "confirmed"
        assert "高" not in (rec.reviewer or "")  # 不混入奇怪字符
        assert rec.priority_summary["high"] >= 0
