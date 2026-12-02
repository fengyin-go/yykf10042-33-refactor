"""共用工作台工作流路由：统一回执回查、H12 双撤回请求、B13 交接复测。

所有命令接口沿用工作台既有的回执写法 ``{ok, message, ...}``：业务受理失败
返回 HTTP 200 且 ``ok=false``（与登记缺字段、动作越界一致），不抛 5xx。
路径与字段同时提供中英文/别名写法，便于按场景原号（B13/H12/终端号）对接。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from app.services import service_for
from app.services import handover as ho
from app.services.workbench_common import build_context, list_receipts, get_receipt

router = APIRouter(tags=["共用工作台工作流"])


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _ctx(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    return build_context(request=request, extra=data)


def _fail(exc: ho.HandoverError) -> dict[str, Any]:
    receipt = exc.receipt
    return {
        "ok": False,
        "message": exc.message,
        "receipt_no": (receipt or {}).get("receipt_no"),
        "receipt": receipt,
    }


def _notice_service():
    return service_for("notice")


def _position_service():
    return service_for("position")


# ---------------------------------------------------------------------------
# 统一回执回查
# ---------------------------------------------------------------------------

@router.get("/api/receipts")
@router.get("/api/receipt")
@router.get("/api/workbench/receipts")
def query_receipts(
    request: Request,
    ref: str | None = Query(default=None),
    ref_no: str | None = Query(default=None),
    编号: str | None = Query(default=None),
    module: str | None = Query(default=None),
    action: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    receipt_no: str | None = Query(default=None),
    terminal: str | None = Query(default=None),
    ok: bool | None = Query(default=None),
    effective: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    q = request.query_params
    ref_value = (
        ref_no or ref or 编号
        or q.get("ref_no") or q.get("refNo") or q.get("ref")
        or q.get("编号") or q.get("原号") or q.get("业务原号")
        or q.get("通告编号") or q.get("通告号") or q.get("notice_no") or q.get("noticeNo")
        or q.get("浮标编号") or q.get("buoy_no") or q.get("board_no")
    )
    terminal_value = terminal or q.get("terminal") or q.get("terminal_id") \
        or q.get("source_terminal") or q.get("终端") or q.get("终端编号")
    rows = list_receipts(
        ref_no=ref_value, module=module or q.get("module"), action=action or q.get("action"),
        kind=kind or q.get("kind"), request_id=request_id or q.get("request_id"),
        receipt_no=receipt_no or q.get("receipt_no"), terminal=terminal_value,
        ok=ok, effective=effective,
    )
    total = len(rows)
    start = (page - 1) * size
    page_rows = rows[start:start + size]
    return {"ok": True, "items": page_rows, "total": total, "page": page, "size": size}


@router.get("/api/receipts/{receipt_no}")
@router.get("/api/receipt/{receipt_no}")
def receipt_detail(receipt_no: str) -> dict[str, Any]:
    receipt = get_receipt(receipt_no)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"回执 {receipt_no} 不存在")
    return {"ok": True, "receipt": receipt, **receipt}


@router.get("/api/workbench/state")
def workbench_state() -> dict[str, Any]:
    """汇总共用工作台状态：交接板 + 回执计数，便于终端/验收发现现状。"""
    boards = ho.list_boards()
    receipts = list_receipts()
    return {
        "ok": True,
        "boards": boards,
        "receipt_total": len(receipts),
        "withdrawals_h12": ho.wb.list_withdrawal_requests("H12") if hasattr(ho, "wb") else [],
    }


# ---------------------------------------------------------------------------
# H12 两个撤回请求：发起与按各自结果回查
# ---------------------------------------------------------------------------

@router.get("/api/withdrawals")
def list_withdrawals(
    request: Request,
    ref: str | None = Query(default=None),
    notice_no: str | None = Query(default=None),
) -> dict[str, Any]:
    notice = ref or notice_no or request.query_params.get("通告编号") or request.query_params.get("ref_no")
    if not notice:
        rows = list_receipts(module="notice", action="撤回记录")
    else:
        rows = ho.wb.list_withdrawal_requests(str(notice))
    return {"ok": True, "items": rows, "total": len(rows), "ref": notice}


@router.post("/api/withdrawals")
async def create_withdrawal(request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    notice_no = str(data.get("notice_no") or data.get("ref_no") or data.get("ref")
                    or data.get("通告编号") or data.get("原号") or "")
    service = _notice_service()
    entry = None
    if data.get("entry_id") or data.get("id"):
        entry = service.get_entry(int(data.get("entry_id") or data.get("id")))
    elif notice_no:
        entry = next((r for r in service.list_entries(size=1_000_000)[0]
                      if str(r.get("通告编号")) == notice_no), None)
    if entry is None:
        return {"ok": False, "message": f"未找到通告 {notice_no or data.get('entry_id')}，无法登记撤回请求"}
    entry_out, message, receipt = service.run_action(int(entry["id"]), "撤回记录", ctx)
    related = ho.wb.list_withdrawal_requests(str(entry.get("通告编号")))
    return {
        "ok": entry_out is not None,
        "message": message,
        "entry": entry_out,
        "receipt": receipt,
        "receipt_no": (receipt or {}).get("receipt_no"),
        "withdrawal_requests": related,
        "requests": related,
    }


@router.get("/api/notice/{entry_id}/withdrawals")
def entry_withdrawals(entry_id: int) -> dict[str, Any]:
    service = _notice_service()
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"航行通告 {entry_id} 不存在或已归档")
    rows = ho.wb.list_withdrawal_requests(str(entry.get("通告编号")))
    return {"ok": True, "entry": entry, "items": rows, "total": len(rows)}


@router.post("/api/notice/{entry_id}/withdrawals")
async def create_entry_withdrawal(entry_id: int, request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    service = _notice_service()
    entry, message, receipt = service.run_action(entry_id, "撤回记录", ctx)
    return {
        "ok": entry is not None, "message": message, "entry": entry,
        "receipt": receipt, "receipt_no": (receipt or {}).get("receipt_no"),
    }


# ---------------------------------------------------------------------------
# 复测准备单 / 记录板
# ---------------------------------------------------------------------------

BOARD_PREFIXES = [
    "/api/handover/boards",
    "/api/retest/boards",
    "/api/preparation/boards",
    "/api/boards",
]
BOARD_PATHS = BOARD_PREFIXES
BOARD_ITEM_PATHS = [f"{prefix}/{{board_no}}/items/{{item}}/fill" for prefix in BOARD_PREFIXES]
BOARD_ACTION_SUFFIX = {
    "sign-out": ho.sign_out,
    "signout": ho.sign_out,
    "sign_in": ho.receive_board,
    "signin": ho.receive_board,
    "receive": ho.receive_board,
    "fill": ho.fill_item,
    "report": ho.supplement_report,
    "sync": ho.sync_events,
    "supplement": ho.supplement_one,
    "submit": ho.submit_inspection,
    "submit-inspection": ho.submit_inspection,
    "inspect": ho.submit_inspection,
}


@router.post(BOARD_PATHS[0])
@router.post(BOARD_PATHS[1])
@router.post(BOARD_PATHS[2])
@router.post(BOARD_PATHS[3])
async def create_board(request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    try:
        board, receipt, created = ho.create_board(data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)
    return {"ok": True,
            "message": receipt["message"],
            "board": board, "entry": board,
            "receipt": receipt, "receipt_no": receipt["receipt_no"],
            "created": created}


@router.get(BOARD_PATHS[0])
@router.get(BOARD_PATHS[1])
@router.get(BOARD_PATHS[2])
@router.get(BOARD_PATHS[3])
def list_boards(request: Request) -> dict[str, Any]:
    q = request.query_params
    boards = ho.list_boards(
        board_no=q.get("board_no") or q.get("原号"),
        notice_no=q.get("notice_no") or q.get("通告编号") or q.get("H12"),
        terminal=q.get("terminal") or q.get("terminal_id"),
        status=q.get("status"),
    )
    return {"ok": True, "items": boards, "total": len(boards)}


@router.get("/api/handover/boards/{board_no}")
@router.get("/api/retest/boards/{board_no}")
@router.get("/api/preparation/boards/{board_no}")
@router.get("/api/boards/{board_no}")
def get_board(board_no: str) -> dict[str, Any]:
    board = ho.get_board(board_no)
    if board is None:
        raise HTTPException(status_code=404, detail=f"准备单 {board_no} 不存在")
    return {"ok": True, "board": board, "entry": board}


def _board_action_route(suffix: str, handler):
    """为同一动作注册 handover/retest/preparation/boards 多套路径。"""
    paths = [f"{prefix}/{{board_no}}/{suffix}" for prefix in BOARD_PREFIXES]

    async def endpoint(board_no: str, request: Request) -> dict[str, Any]:
        data = await _body(request)
        ctx = _ctx(request, data)
        try:
            if handler is ho.fill_item:
                item = data.get("item") or data.get("item_key") or data.get("项") or 1
                result = handler(board_no, item, data, ctx)
            elif handler is ho.submit_inspection:
                result = handler(board_no, data, ctx,
                                 position_service=_position_service(),
                                 notice_service=_notice_service())
            else:
                result = handler(board_no, data, ctx)
        except ho.HandoverError as exc:
            return _fail(exc)
        result.setdefault("ok", True)
        return result

    endpoint.__name__ = f"board_{suffix.replace('-', '_')}_endpoint"
    for path in paths:
        router.add_api_route(path, endpoint, methods=["POST"],
                             name=endpoint.__name__, tags=["共用工作台工作流"])
    return endpoint


for _suffix, _handler in BOARD_ACTION_SUFFIX.items():
    _board_action_route(_suffix, _handler)


@router.post(BOARD_ITEM_PATHS[0])
@router.post(BOARD_ITEM_PATHS[1])
@router.post(BOARD_ITEM_PATHS[2])
@router.post(BOARD_ITEM_PATHS[3])
async def fill_board_item(board_no: str, item: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    try:
        result = ho.fill_item(board_no, item, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)
    return result


@router.post("/api/handover/sync")
@router.post("/api/retest/sync")
async def sync_all(request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    board_no = str(data.get("board_no") or data.get("原号") or "")
    try:
        result = ho.sync_events(board_no, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)
    return result


# ---------------------------------------------------------------------------
# 终端侧（离线）视角与终端本地动作：模拟两个值班终端的本地持久化
# ---------------------------------------------------------------------------

@router.get("/api/terminal/{terminal}/board/{board_no}")
@router.get("/api/terminals/{terminal}/boards/{board_no}")
def terminal_board(terminal: str, board_no: str) -> dict[str, Any]:
    return ho.terminal_view(terminal, board_no)


@router.post("/api/terminal/{terminal}/boards/{board_no}/sign-out")
async def terminal_signout(terminal: str, board_no: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    data["terminal"] = terminal
    data["offline"] = True
    ctx = _ctx(request, data)
    try:
        return ho.sign_out(board_no, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)


@router.post("/api/terminal/{terminal}/boards/{board_no}/receive")
async def terminal_receive(terminal: str, board_no: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    data["terminal"] = terminal
    data["offline"] = True
    ctx = _ctx(request, data)
    try:
        return ho.receive_board(board_no, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)


@router.post("/api/terminal/{terminal}/boards/{board_no}/items/{item}/fill")
async def terminal_fill(terminal: str, board_no: str, item: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    data["terminal"] = terminal
    data["offline"] = True
    ctx = _ctx(request, data)
    try:
        return ho.fill_item(board_no, item, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)


@router.post("/api/terminal/{terminal}/boards/{board_no}/report")
async def terminal_report(terminal: str, board_no: str, request: Request) -> dict[str, Any]:
    data = await _body(request)
    data["terminal"] = terminal
    data["offline"] = True
    ctx = _ctx(request, data)
    try:
        return ho.supplement_report(board_no, data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)


# ---------------------------------------------------------------------------
# 浮标定位记录上的正式送检快捷路径（沿用 position 原状态流转）
# ---------------------------------------------------------------------------

@router.post("/api/position/{entry_id}/submit-inspection")
async def position_submit_inspection(entry_id: int, request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    service = _position_service()
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"浮标定位 {entry_id} 不存在或已归档")
    board_no = str(data.get("board_no") or entry.get("浮标编号") or "")
    try:
        return ho.submit_inspection(board_no, data, ctx,
                                   position_service=service, notice_service=_notice_service())
    except ho.HandoverError as exc:
        return _fail(exc)


# ---------------------------------------------------------------------------
# 统一命令入口（便于按 command 风格对接）
# ---------------------------------------------------------------------------

_COMMAND_HANDLERS = {
    "create_board": ("board", ho.create_board),
    "register_board": ("board", ho.create_board),
    "create_preparation": ("board", ho.create_board),
    "sign_out": ("board_no", ho.sign_out),
    "signout": ("board_no", ho.sign_out),
    "签出": ("board_no", ho.sign_out),
    "receive": ("board_no", ho.receive_board),
    "signin": ("board_no", ho.receive_board),
    "签收": ("board_no", ho.receive_board),
    "接板": ("board_no", ho.receive_board),
    "fill": ("item", ho.fill_item),
    "fill_item": ("item", ho.fill_item),
    "填写": ("item", ho.fill_item),
    "report": ("board_no", ho.supplement_report),
    "补报": ("board_no", ho.supplement_report),
    "sync": ("board_no", ho.sync_events),
    "supplement": ("board_no", ho.supplement_one),
    "submit": ("submit", ho.submit_inspection),
    "submit_inspection": ("submit", ho.submit_inspection),
    "正式送检": ("submit", ho.submit_inspection),
}


@router.post("/api/workbench/command")
@router.post("/api/handover/command")
async def workbench_command(request: Request) -> dict[str, Any]:
    data = await _body(request)
    ctx = _ctx(request, data)
    command = str(data.get("command") or data.get("type") or data.get("action") or "")
    spec = _COMMAND_HANDLERS.get(command)
    if spec is None:
        return {"ok": False,
                "message": f"未知工作台命令：{command}；支持 {sorted(set(_COMMAND_HANDLERS))}"}
    kind, handler = spec
    try:
        if kind == "board":
            board, receipt, created = handler(data, ctx)
            return {"ok": True, "message": receipt["message"], "board": board,
                    "receipt": receipt, "receipt_no": receipt["receipt_no"], "created": created}
        if kind == "item":
            item = data.get("item") or data.get("item_key") or data.get("项") or 1
            return handler(str(data.get("board_no") or data.get("原号") or ""), item, data, ctx)
        if kind == "submit":
            return handler(str(data.get("board_no") or data.get("原号") or ""), data, ctx,
                           position_service=_position_service(), notice_service=_notice_service())
        return handler(str(data.get("board_no") or data.get("原号") or ""), data, ctx)
    except ho.HandoverError as exc:
        return _fail(exc)
