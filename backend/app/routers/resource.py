"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。

登记与动作共用 :mod:`app.services.workbench_common` 的受理检查、请求来源与
回执规则；响应仍是 ``ActionResult{ok, message, entry}``，额外附带最新回执，
旧按钮与旧响应字段保持不变。
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.services.workbench_common import build_context

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("﻿")  # UTF-8 BOM，方便 Excel 正确识别中文
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload, request: Request) -> ActionResult:
    service = require_service(module)
    context = build_context(request=request, payload=payload)
    entry, missing, receipt = service.create_entry(payload.values, context)
    if missing:
        return ActionResult(
            ok=False,
            message=f"缺少必填字段：{'、'.join(missing)}",
            receipt_no=receipt.get("receipt_no") if receipt else None,
            receipt=receipt,
        )
    return ActionResult(
        ok=True,
        message=f"{service.ENTITY}已登记",
        entry=entry,
        receipt_no=receipt.get("receipt_no") if receipt else None,
        receipt=receipt,
    )


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(
    module: str, entry_id: int, payload: ActionPayload, request: Request
) -> ActionResult:
    service = require_service(module)
    context = build_context(request=request, payload=payload)
    entry, message, receipt = service.run_action(entry_id, payload.action.strip(), context)
    return ActionResult(
        ok=entry is not None,
        message=message,
        entry=entry,
        receipt_no=receipt.get("receipt_no") if receipt else None,
        receipt=receipt,
    )
