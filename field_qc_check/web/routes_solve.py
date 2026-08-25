"""HTTP /solve 端点 — multipart 上传 → 求解 → 落盘 → 结构化响应。

端点
====

- ``POST /api/v1/solve``：multipart/form-data 上传
  ``indicators.xlsx``（脱敏指标 Excel）+ ``policy.json``（制度红线），
  可选 ``reviewer`` / ``baseline_window`` → 走 loader → factory →
  solve → ledger → 返回 ``{ok, data: {run_id, ...}, error}``。

设计要点
========

- 走统一响应信封 ``{ok: bool, data: ..., error: {message, code}}``；
- 落盘到临时文件再喂给 loader，避免污染磁盘；
- 校验失败抛 ``HTTPException(detail={...})``，由 ``app.py`` 顶层异常
  处理器与 FastAPI 默认行为一起包装成结构化 JSON；
- CORS 关、本轮不鉴权（占位注释）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from field_qc_check.dsl.expand import build_factory_dispatch
from field_qc_check.dsl.loaders import (
    build_problem,
    load_indicators,
    load_policy,
)
from field_qc_check.ledger.store import save_run
from field_qc_check.solver.fit import solve as solve_lsq
from field_qc_check.solver.priority import rank_many
from field_qc_check.solver.residual import build_residual_table


router = APIRouter()


# 与 CLI 评审回退保持一致
NON_TTY_REVIEWER_FALLBACK = "demo"


def _resolve_reviewer(reviewer: Optional[str]) -> str:
    """解析 reviewer：参数 > 环境变量 > 非 TTY 默认 demo。"""

    if reviewer is not None and reviewer.strip():
        return reviewer.strip()
    env_val = os.environ.get("FIELD_QC_DEFAULT_REVIEWER")
    if env_val and env_val.strip():
        return env_val.strip()
    # FastAPI 请求线程通常无 TTY；保守回退
    return NON_TTY_REVIEWER_FALLBACK


def _runs_dir(request: Request) -> Path:
    """从 app.state 读取 runs_dir；测试用 create_app(runs_dir=...) 注入。"""

    return Path(request.app.state.runs_dir)


def _ok(data: Any) -> dict:
    return {"ok": True, "data": data, "error": None}


def _err(message: str, code: str = "bad_request", status: int = 400):
    """构造 HTTPException（由 FastAPI 转为 4xx JSON 响应）。"""

    raise HTTPException(
        status_code=status,
        detail={"ok": False, "data": None, "error": {"message": message, "code": code}},
    )


@router.post("/solve", summary="上传指标 Excel + 制度红线并求解")
async def solve(
    request: Request,
    indicators: UploadFile = File(..., description="脱敏指标 Excel（.xlsx）"),
    policy: UploadFile = File(..., description="制度红线 JSON"),
    reviewer: Optional[str] = Form(None, description="复核人姓名"),
    baseline_window: int = Form(6, description="历史同期均值窗口月数 [1, 24]"),
) -> dict:
    """走 loader → factory → solve → ledger 全流程，返回 run_id + 摘要。"""

    if not (1 <= baseline_window <= 24):
        _err("baseline_window 必须在 [1, 24] 内", code="bad_window")

    runs_dir = _runs_dir(request)
    runs_dir.mkdir(parents=True, exist_ok=True)

    # ---- 落盘到临时文件，喂给 loader ----
    with tempfile.NamedTemporaryFile(
        suffix=".xlsx", delete=False
    ) as tmp_xlsx, tempfile.NamedTemporaryFile(
        suffix=".json", delete=False, mode="w", encoding="utf-8"
    ) as tmp_json:
        # 写 Excel
        content = await indicators.read()
        tmp_xlsx.write(content)
        tmp_xlsx_path = Path(tmp_xlsx.name)
        # 写 policy JSON（保留中文）
        policy_bytes = await policy.read()
        tmp_json.write(policy_bytes.decode("utf-8"))
        tmp_json_path = Path(tmp_json.name)

    try:
        # ---- 加载 ----
        try:
            valid, bad = load_indicators(tmp_xlsx_path)
        except ValueError as e:
            _err(f"指标 Excel 加载失败：{e}", code="bad_excel")
        except Exception as e:  # noqa: BLE001
            _err(f"指标 Excel 解析异常：{e}", code="bad_excel")

        if not valid:
            _err("Excel 无合法行", code="empty_excel")

        try:
            redline = load_policy(tmp_json_path)
        except ValueError as e:
            _err(f"制度红线 JSON 加载失败：{e}", code="bad_policy")
        except Exception as e:  # noqa: BLE001
            _err(f"制度红线 JSON 解析异常：{e}", code="bad_policy")

        spec = build_problem(valid, redline, baseline_window=baseline_window)

        # ---- 求解 ----
        problem = build_factory_dispatch(spec)
        solver_result = solve_lsq(problem)
        rows = build_residual_table(solver_result, problem)
        rank_many(rows)

        # ---- 落盘 ----
        reviewer_clean = _resolve_reviewer(reviewer)
        run_id, _ledger_path, record = save_run(
            runs_dir,
            None,
            problem,
            solver_result,
            rows,
            policy_version=redline.policy_version,
            source=redline.source,
            reviewer=reviewer_clean,
        )

        return _ok(
            {
                "run_id": run_id,
                "problem_hash": record.problem_hash,
                "policy_version": record.policy_version,
                "source": record.source,
                "reviewer": record.reviewer,
                "residual_count": len(record.residuals),
                "summary": dict(record.priority_summary or {}),
                "solver_meta": {
                    "status": solver_result.status,
                    "nfev": solver_result.nfev,
                    "infeasible_bounds": [
                        b.to_dict() for b in solver_result.infeasible_bounds
                    ],
                },
            }
        )
    finally:
        # 清理临时文件
        try:
            tmp_xlsx_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            tmp_json_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass