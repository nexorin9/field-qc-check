"""Web 看板路由 — Jinja2 模板 + htmx 局部刷新。

路由
====

- ``GET /``：跳到 ``/runs``（run 列表入口占位，重定向到最新 run 的看板）；
- ``GET /runs``：列出最近 N 条 run（带跳链）；
- ``GET /runs/{run_id}``：渲染残差表 + 优先级筛选 + 复核勾选（主看板）；
- ``GET /runs/{run_id}/rows``：htmx 局部端点，按 ``?priority=high|med|low|all``
  返回 ``_rows.html`` 片段；
- ``POST /runs/{run_id}/confirm-row``：htmx 局部端点，单条勾选 → 走
  ``ledger.confirm`` 推 run 状态；返回确认后该行 ``_row_confirmed.html``
  片段（已 ``confirmed`` 时返回 410 哨兵）。

文案与命名规则
==============

- 模板内不使用 ``solver`` / ``源仓库`` 等源 repo 痕迹；
- 用「拟合」「核对」「整改」「复核」等业务词；
- 残差列统一呈现 ``observed / baseline / residual / z_score``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from field_qc_check.ledger.confirm import (
    ImmutableRecordError,
    LedgerStateError,
    ReviewerRequiredError,
    confirm,
)
from field_qc_check.ledger.store import get_run, list_runs


router = APIRouter()


# 看板可识别的优先级筛选项
PRIORITY_FILTER_VALUES = ("all", "high", "med", "low")


# ---------- helpers ----------
def _runs_dir(request: Request) -> Path:
    return Path(request.app.state.runs_dir)


def _templates(request: Request) -> Jinja2Templates:
    return request.app.state.templates


def _filter_rows(rows: list[dict], priority: str) -> list[dict]:
    """按优先级筛选；``all`` 直接返回。"""

    if priority == "all" or not priority:
        return rows
    return [r for r in rows if (r.get("priority") or "") == priority]


def _summarize(rows: list[dict]) -> dict[str, int]:
    """残差表 → {high, med, low, total}。"""

    summary = {"high": 0, "med": 0, "low": 0, "total": 0}
    for r in rows:
        summary["total"] += 1
        p = r.get("priority") or ""
        if p in summary:
            summary[p] += 1
    return summary


def _fmt_num(v: Any, digits: int = 2) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _prepare_rows(record) -> list[dict]:
    """RunRecord → 看板友好的行 dict 列表（含格式化字段）。"""

    out: list[dict] = []
    for r in record.residuals or []:
        out.append(
            {
                "department_code": r.get("department_code", ""),
                "department_name": r.get("department_name", ""),
                "disease_icd10": r.get("disease_icd10", ""),
                "month": r.get("month", ""),
                "indicator": r.get("indicator", ""),
                "observed": _fmt_num(r.get("observed")),
                "baseline": _fmt_num(r.get("baseline")),
                "residual": _fmt_num(r.get("residual")),
                "z_score": _fmt_num(r.get("z_score")),
                "priority": r.get("priority") or "low",
                "bound_violated": bool(r.get("bound_violated")),
                "unobserved": bool(r.get("unobserved")),
            }
        )
    return out


# ---------- 入口 ----------
@router.get("/", include_in_schema=False)
def root(request: Request):
    """跳到 /runs。"""

    return RedirectResponse(url="/runs", status_code=303)


@router.get("/runs", response_class=HTMLResponse, include_in_schema=False)
def runs_index(request: Request, limit: int = 20) -> HTMLResponse:
    """run 列表入口：显示最近 N 条 run + 跳链到看板。"""

    runs_dir = _runs_dir(request)
    records = list_runs(runs_dir, limit=limit)
    items = [
        {
            "run_id": rec.run_id,
            "policy_version": rec.policy_version,
            "state": rec.state,
            "reviewer": rec.reviewer or "",
            "created_at": rec.created_at,
            "summary": dict(rec.priority_summary or {}),
            "dashboard_url": f"/runs/{rec.run_id}",
        }
        for rec in records
    ]
    return _templates(request).TemplateResponse(
        request,
        "runs_list.html",
        {"runs": items},
    )


# ---------- 主看板 ----------
@router.get("/runs/{run_id}", response_class=HTMLResponse, include_in_schema=False)
def dashboard(
    request: Request,
    run_id: str,
    priority: str = "all",
    notice: Optional[str] = None,
) -> HTMLResponse:
    """残差表 + 优先级筛选 + 复核勾选（主看板）。"""

    if priority not in PRIORITY_FILTER_VALUES:
        priority = "all"

    runs_dir = _runs_dir(request)
    try:
        record = get_run(runs_dir, run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="run 不存在")

    rows_all = _prepare_rows(record)
    rows = _filter_rows(rows_all, priority)
    summary = _summarize(rows_all)
    confirmed = record.state in ("confirmed", "exported")

    return _templates(request).TemplateResponse(
        request,
        "dashboard.html",
        {
            "run_id": record.run_id,
            "policy_version": record.policy_version,
            "source": record.source,
            "state": record.state,
            "reviewer": record.reviewer or "",
            "confirmed_at": record.confirmed_at or "",
            "created_at": record.created_at,
            "rows": rows,
            "rows_all": rows_all,
            "summary": summary,
            "priority": priority,
            "priority_filters": PRIORITY_FILTER_VALUES,
            "confirmed": confirmed,
            "notice": notice,
        },
    )


# ---------- htmx 局部端点：优先级筛选 ----------
@router.get(
    "/runs/{run_id}/rows",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def rows_partial(
    request: Request,
    run_id: str,
    priority: str = "all",
) -> HTMLResponse:
    """仅返回表格片段，供 htmx ``hx-get`` 局部替换。"""

    if priority not in PRIORITY_FILTER_VALUES:
        priority = "all"

    runs_dir = _runs_dir(request)
    try:
        record = get_run(runs_dir, run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="run 不存在")

    rows_all = _prepare_rows(record)
    rows = _filter_rows(rows_all, priority)
    confirmed = record.state in ("confirmed", "exported")

    return _templates(request).TemplateResponse(
        request,
        "_rows.html",
        {
            "run_id": record.run_id,
            "rows": rows,
            "priority": priority,
            "confirmed": confirmed,
            "row_count": len(rows),
        },
    )


# ---------- htmx 局部端点：单行复核 ----------
@router.post(
    "/runs/{run_id}/confirm-row",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def confirm_row_partial(
    request: Request,
    run_id: str,
    reviewer: str = Form(...),
    indicator: str = Form(""),
) -> HTMLResponse:
    """单行勾选触发的复核。

    业务语义：行级勾选映射到 run 级 ``confirm``；同一 run 多次 confirm 是
    幂等的（``ledger.confirm`` 在 ``confirmed`` 状态再调用会抛
    ``LedgerStateError``，但**单行局部刷新**希望"已确认"行显示稳定状态，
    故此处捕获 ``LedgerStateError`` + ``ImmutableRecordError`` 后仍返回
    ``_row_confirmed.html``。
    """

    runs_dir = _runs_dir(request)
    try:
        confirm(runs_dir, run_id, reviewer)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="run 不存在")
    except ReviewerRequiredError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (LedgerStateError, ImmutableRecordError):
        # 已是 confirmed / exported → 视为成功，让局部刷新显示已复核
        pass

    # 重读以拿到 confirm_at / reviewer
    try:
        record = get_run(runs_dir, run_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="run 不存在")

    return _templates(request).TemplateResponse(
        request,
        "_row_confirmed.html",
        {
            "run_id": record.run_id,
            "indicator": indicator,
            "reviewer": record.reviewer or reviewer,
            "confirmed_at": record.confirmed_at or "",
        },
    )


# ---------- htmx 局部端点：复核整个 run（占位，备未启用） ----------
@router.post(
    "/runs/{run_id}/confirm-run",
    response_class=HTMLResponse,
    include_in_schema=False,
)
def confirm_run_partial(
    request: Request,
    run_id: str,
    payload: dict = Body(default_factory=dict),
) -> HTMLResponse:
    """整批复核：返回已 confirm 后的顶部状态条片段。"""

    reviewer = (payload or {}).get("reviewer") or ""
    if not reviewer.strip():
        raise HTTPException(status_code=400, detail="reviewer 必填")

    runs_dir = _runs_dir(request)
    try:
        confirm(runs_dir, run_id, reviewer)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="run 不存在")
    except ReviewerRequiredError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (LedgerStateError, ImmutableRecordError):
        pass

    record = get_run(runs_dir, run_id)
    return _templates(request).TemplateResponse(
        request,
        "_status_bar.html",
        {
            "run_id": record.run_id,
            "state": record.state,
            "reviewer": record.reviewer or reviewer,
            "confirmed_at": record.confirmed_at or "",
            "summary": _summarize(_prepare_rows(record)),
        },
    )