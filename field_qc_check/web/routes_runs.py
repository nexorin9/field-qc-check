"""HTTP /runs/* 端点 — run 详情 / 复核 / 导出。

端点
====

- ``GET /api/v1/runs/{run_id}``：返回 run 详情（policy_version / 残差表 / 摘要）；
- ``POST /api/v1/runs/{run_id}/confirm``：JSON body ``{"reviewer": "..."}``
  推 ``proposed → confirmed``；
- ``GET /api/v1/runs/{run_id}/export``：返回 Excel 流（从 confirmed run 导出）。

设计要点
========

- 本模块是 task 25 从 ``routes.py`` 拆出的独立模块，仅承载 run 生命周期
  相关端点；``POST /api/v1/solve`` 在 ``routes_solve.py``；
- 走统一响应信封 ``{ok: bool, data: ..., error: {message, code}}``；
- reviewer 解析与 ``routes_solve.py`` 一致：参数 > 环境变量 > 非 TTY 回退
  ``demo``；
- 状态推进统一委托 ``ledger.state`` 真源（task 21 拆分），不直接调用
  ``confirm.py``；
- CORS 关、本轮不鉴权（占位注释）。
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse

from field_qc_check.ledger.store import get_run
from field_qc_check.ledger.state import (
    ImmutableRecordError,
    InvalidTransition,
    LedgerStateError,
    ReviewerRequiredError,
    confirm,
    export_run,
)


router = APIRouter()


# ---------- 常量：导出表列序（与 CLI export 对齐）----------
EXPORT_TABLE_COLUMNS: list[str] = [
    "department_code",
    "department_name",
    "disease_icd10",
    "month",
    "indicator",
    "observed",
    "baseline",
    "residual",
    "z_score",
    "priority",
    "bound_violated",
    "unobserved",
    "policy_version",
    "source",
    "reviewer",
    "confirm_at",
    "exported_at",
]


# 与 CLI 评审回退保持一致
NON_TTY_REVIEWER_FALLBACK = "demo"


# ---------- helper ----------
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


def _record_to_response_dict(record) -> dict[str, Any]:
    """RunRecord → 响应 dict（去 meta / solver_result 等大块）。"""

    return {
        "run_id": record.run_id,
        "state": record.state,
        "policy_version": record.policy_version,
        "source": record.source,
        "reviewer": record.reviewer,
        "created_at": record.created_at,
        "confirmed_at": record.confirmed_at,
        "exported_at": record.exported_at,
        "problem_hash": record.problem_hash,
        "priority_summary": dict(record.priority_summary or {}),
        "solver_result": {
            "fitted_baselines": dict(
                (record.solver_result or {}).get("fitted_baselines", {})
            ),
            "status": (record.solver_result or {}).get("status"),
            "nfev": (record.solver_result or {}).get("nfev"),
            "infeasible_bounds": (record.solver_result or {}).get(
                "infeasible_bounds", []
            ),
            "meta": (record.solver_result or {}).get("meta", {}),
        },
        "residuals": list(record.residuals or []),
    }


def _ok(data: Any) -> dict:
    return {"ok": True, "data": data, "error": None}


def _err(message: str, code: str = "bad_request", status: int = 400):
    """构造 HTTPException（由 FastAPI 转为 4xx JSON 响应）。"""

    raise HTTPException(
        status_code=status,
        detail={"ok": False, "data": None, "error": {"message": message, "code": code}},
    )


# ---------- GET /runs/{run_id} ----------
@router.get("/runs/{run_id}", summary="查询 run 详情（残差表 + 摘要）")
async def get_run_route(request: Request, run_id: str) -> dict:
    runs_dir = _runs_dir(request)
    try:
        record = get_run(runs_dir, run_id)
    except FileNotFoundError:
        _err(f"run 不存在：{run_id}", code="not_found", status=404)
    return _ok(_record_to_response_dict(record))


# ---------- POST /runs/{run_id}/confirm ----------
@router.post(
    "/runs/{run_id}/confirm",
    summary="复核签字（推状态 proposed → confirmed）",
)
async def confirm_run(
    request: Request,
    run_id: str,
    body: dict = Body(default_factory=dict),
) -> dict:
    runs_dir = _runs_dir(request)
    reviewer = body.get("reviewer") if isinstance(body, dict) else None
    if not reviewer or not str(reviewer).strip():
        _err("reviewer 必填（confirm 必须由人签字）", code="missing_reviewer")

    try:
        record = confirm(runs_dir, run_id, str(reviewer).strip())
    except FileNotFoundError:
        _err(f"run 不存在：{run_id}", code="not_found", status=404)
    except ReviewerRequiredError as e:
        _err(str(e), code="missing_reviewer", status=400)
    except InvalidTransition as e:
        _err(str(e), code="invalid_transition", status=409)
    except ImmutableRecordError as e:
        _err(str(e), code="immutable", status=409)
    except LedgerStateError as e:  # 兜底旧别名
        _err(str(e), code="invalid_transition", status=409)

    return _ok(
        {
            "run_id": record.run_id,
            "state": record.state,
            "reviewer": record.reviewer,
            "confirm_at": record.confirmed_at,
        }
    )


# ---------- GET /runs/{run_id}/export ----------
@router.get(
    "/runs/{run_id}/export",
    summary="导出整改清单 Excel（流式响应）",
)
async def export_run_route(
    request: Request,
    run_id: str,
    reviewer: Optional[str] = None,
) -> StreamingResponse:
    """从 confirmed run 导出 Excel。

    出于对称性，``reviewer`` 作为 query 参数提供；缺省时复用
    ``FIELD_QC_DEFAULT_REVIEWER``。
    """

    runs_dir = _runs_dir(request)
    reviewer_clean = _resolve_reviewer(reviewer)

    try:
        record = export_run(runs_dir, run_id, reviewer_clean)
    except FileNotFoundError:
        _err(f"run 不存在：{run_id}", code="not_found", status=404)
    except ReviewerRequiredError as e:
        _err(str(e), code="missing_reviewer", status=400)
    except InvalidTransition as e:
        _err(str(e), code="invalid_transition", status=409)
    except ImmutableRecordError as e:
        _err(str(e), code="immutable", status=409)
    except LedgerStateError as e:  # 兜底旧别名
        _err(str(e), code="invalid_transition", status=409)

    # 组装审计字段 + 残差行
    audit = {
        "reviewer": record.reviewer or "",
        "confirm_at": record.confirmed_at or "",
        "exported_at": record.exported_at or "",
    }
    rows_dicts: list[dict] = []
    for r in record.residuals or []:
        d = dict(r)
        d.update(audit)
        rows_dicts.append({k: d.get(k) for k in EXPORT_TABLE_COLUMNS})

    df = pd.DataFrame(rows_dicts, columns=EXPORT_TABLE_COLUMNS)

    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    buf.seek(0)

    filename = f"{run_id}_remediation.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Run-Id": run_id,
            "X-Policy-Version": record.policy_version or "",
        },
    )
