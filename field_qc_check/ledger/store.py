"""append-only run 落盘。

每个 run 对应 ``runs/<run_id>.json`` 一份 JSON，含：

- ``run_id`` (uuid4 hex)
- ``problem_hash`` —— 幂等键，同 problem 重放结果一致
- ``policy_version`` / ``source`` —— 口径标签
- ``reviewer`` / ``state`` / ``created_at`` / ``confirmed_at`` / ``exported_at``
- ``solver_result`` —— 求解产物（含 fitted_baselines / infeasible_bounds 等）
- ``residuals`` —— 残差表（list[ResidualRow.to_dict()]）
- ``priority_summary`` —— {high: n, med: n, low: n, total: n}
- ``problem_snapshot`` —— Problem.to_dict() 完整快照，便于审计 + replay

append-only 规则：

- 同一 ``run_id`` 不能重复 save_run；
- 已 confirmed / exported 的 run，其快照不能整体重写（见 confirm 模块）；
- ``list_runs`` 按 mtime desc 排，便于 CLI / Web 看板展示。
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from field_qc_check.ledger.hash import canonical_json, compute_problem_hash
from field_qc_check.solver.fit import SolverResult
from field_qc_check.solver.residual import ResidualRow


# 落盘目录默认相对路径（可被 override）
DEFAULT_RUNS_DIRNAME = "runs"


# run_id 字符集限定：字母数字 + dash / underscore，长度 4–64，禁止路径穿越字符。
# 真实生产 run_id 由 uuid4().hex 生成（32 位 hex + dash 间隔）；测试可使用更短
# 的语义化 id（如 "rt-001"）。
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$")
PRIORITY_VALUES = ("high", "med", "low")


def _utc_now_iso() -> str:
    """UTC ISO8601，秒精度，Z 后缀。"""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _new_run_id() -> str:
    return uuid.uuid4().hex


def _priority_summary(residuals: Iterable[ResidualRow]) -> dict[str, int]:
    """统计 priority 计数；空输入返回全 0。"""

    counter: Counter[str] = Counter()
    total = 0
    for row in residuals:
        total += 1
        prio = getattr(row, "priority", None)
        if prio in PRIORITY_VALUES:
            counter[prio] += 1
    return {
        "high": int(counter.get("high", 0)),
        "med": int(counter.get("med", 0)),
        "low": int(counter.get("low", 0)),
        "total": total,
        "unranked": total - sum(counter.values()),
    }


@dataclass
class RunRecord:
    """单次 run 的落盘快照。

    ``reviewer`` / ``confirmed_at`` / ``exported_at`` 由 confirm / export
    阶段填；初次 save_run 时 state = "proposed"。
    """

    run_id: str
    problem_hash: str
    policy_version: str
    source: str = ""
    state: str = "proposed"  # proposed / confirmed / exported
    reviewer: Optional[str] = None
    created_at: str = field(default_factory=_utc_now_iso)
    confirmed_at: Optional[str] = None
    exported_at: Optional[str] = None
    solver_result: dict = field(default_factory=dict)
    residuals: list[dict] = field(default_factory=list)
    priority_summary: dict = field(default_factory=dict)
    problem_snapshot: dict = field(default_factory=dict)
    # 审计 / 复算辅助
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    def canonical(self) -> str:
        """确定性序列化，供 equality / 哈希复用。"""
        return canonical_json(self.to_dict())


class RunStore:
    """runs/ 目录的简易封装。"""

    def __init__(self, runs_dir: Union[str, Path]):
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 路径 helper ----------
    def _path_for(self, run_id: str) -> Path:
        if not RUN_ID_PATTERN.match(run_id):
            raise ValueError(f"非法 run_id：{run_id!r}（须匹配 {RUN_ID_PATTERN.pattern}）")
        return self.runs_dir / f"{run_id}.json"

    # ---------- 落盘 / 读取 ----------
    def save(
        self,
        run_id: str,
        problem_hash: str,
        policy_version: str,
        solver_result: SolverResult,
        residuals: list[ResidualRow],
        problem_snapshot: dict,
        *,
        source: str = "",
        reviewer: Optional[str] = None,
        meta: Optional[dict] = None,
    ) -> RunRecord:
        """新建一条 run。已存在 run_id → ``FileExistsError``。"""

        path = self._path_for(run_id)
        if path.exists():
            raise FileExistsError(f"run 已存在，禁止覆盖：{path}")

        record = RunRecord(
            run_id=run_id,
            problem_hash=problem_hash,
            policy_version=policy_version,
            source=source,
            state="proposed",
            reviewer=reviewer,
            solver_result=_solver_to_dict(solver_result),
            residuals=[r.to_dict() if hasattr(r, "to_dict") else dict(r) for r in residuals],
            priority_summary=_priority_summary(residuals),
            problem_snapshot=problem_snapshot or {},
            meta=meta or {},
        )
        _atomic_write_json(path, record.to_dict())
        return record

    def get(self, run_id: str) -> RunRecord:
        path = self._path_for(run_id)
        if not path.exists():
            raise FileNotFoundError(f"run 不存在：{run_id}")
        return _read_json_as_record(path)

    def list(self, *, limit: Optional[int] = None) -> list[RunRecord]:
        """按 mtime desc 列台账。limit 截断。"""

        items: list[tuple[float, RunRecord]] = []
        for p in sorted(self.runs_dir.glob("*.json")):
            try:
                rec = _read_json_as_record(p)
            except (OSError, json.JSONDecodeError):
                continue
            items.append((p.stat().st_mtime, rec))
        items.sort(key=lambda kv: kv[0], reverse=True)
        out = [r for _, r in items]
        if limit is not None:
            out = out[: int(limit)]
        return out

    def exists(self, run_id: str) -> bool:
        try:
            return self._path_for(run_id).exists()
        except ValueError:
            return False

    def path_of(self, run_id: str) -> Path:
        return self._path_for(run_id)

    def update_mutable_fields(
        self,
        run_id: str,
        *,
        reviewer: Optional[str],
        state: str,
        confirmed_at: Optional[str] = None,
        exported_at: Optional[str] = None,
    ) -> RunRecord:
        """对记录进行「状态推进」更新（非覆盖 ledger 内容，只改 reviewer/state/时间戳）。

        confirm/export 内部调用；显式公开便于测试。
        """

        path = self._path_for(run_id)
        if not path.exists():
            raise FileNotFoundError(f"run 不存在：{run_id}")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["reviewer"] = reviewer
        data["state"] = state
        data["confirmed_at"] = confirmed_at
        data["exported_at"] = exported_at
        _atomic_write_json(path, data)
        return _read_json_as_record(path)


# ---------- 模块级便捷函数 ----------
def save_run(
    runs_dir: Union[str, Path],
    run_id: Optional[str],
    problem: Any,
    solver_result: SolverResult,
    residuals: list[ResidualRow],
    *,
    policy_version: str,
    source: str = "",
    reviewer: Optional[str] = None,
    meta: Optional[dict] = None,
) -> tuple[str, Path, RunRecord]:
    """便利函数：算 problem_hash + 落盘 + 返回 (run_id, path, record)。"""

    problem_hash = compute_problem_hash(problem)
    actual_run_id = run_id or _new_run_id()
    store = RunStore(runs_dir)
    record = store.save(
        run_id=actual_run_id,
        problem_hash=problem_hash,
        policy_version=policy_version,
        solver_result=solver_result,
        residuals=residuals,
        problem_snapshot=getattr(problem, "to_dict", lambda: problem)(),
        source=source,
        reviewer=reviewer,
        meta=meta,
    )
    return actual_run_id, store.path_of(actual_run_id), record


def get_run(runs_dir: Union[str, Path], run_id: str) -> RunRecord:
    return RunStore(runs_dir).get(run_id)


def list_runs(runs_dir: Union[str, Path], *, limit: Optional[int] = None) -> list[RunRecord]:
    return RunStore(runs_dir).list(limit=limit)


def record_residual_summary(record: RunRecord) -> dict[str, int]:
    """暴露供 dashboard / show 命令复用。"""

    return dict(record.priority_summary or {})


# ---------- 私有工具 ----------
def _solver_to_dict(solver_result: SolverResult) -> dict:
    if hasattr(solver_result, "to_dict"):
        return solver_result.to_dict()
    if isinstance(solver_result, dict):
        return solver_result
    return {"repr": repr(solver_result)}


def _atomic_write_json(path: Path, data: dict) -> None:
    """atomic write：先写 .tmp，再 rename，避免半截文件。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _read_json_as_record(path: Path) -> RunRecord:
    data = json.loads(path.read_text(encoding="utf-8"))
    return RunRecord(
        run_id=data.get("run_id", path.stem),
        problem_hash=data.get("problem_hash", ""),
        policy_version=data.get("policy_version", ""),
        source=data.get("source", ""),
        state=data.get("state", "proposed"),
        reviewer=data.get("reviewer"),
        created_at=data.get("created_at") or _utc_now_iso(),
        confirmed_at=data.get("confirmed_at"),
        exported_at=data.get("exported_at"),
        solver_result=data.get("solver_result", {}) or {},
        residuals=list(data.get("residuals", []) or []),
        priority_summary=dict(data.get("priority_summary", {}) or {}),
        problem_snapshot=dict(data.get("problem_snapshot", {}) or {}),
        meta=dict(data.get("meta", {}) or {}),
    )
