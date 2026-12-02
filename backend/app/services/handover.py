"""复测准备单（待复测记录板）交接领域服务。

业务场景（S11）：

* 复测 B13 关联航行通告 H12；H12 有两个撤回请求，各自留回执、按结果回查，
  其中只有“有效撤回处置”能为 B13 的正式送检放行；
* 交班断网时，原班在原终端把 B13 准备单签出（签出联），中央没有这笔签发/
  领取记录；接班台（唯一指定终端）必须在复网前“实际签收”并填写第一项准备，
  离线重开后仍按原号继续填写下一项；
* 同一交接只有指定接班台能实际签收一次，其他终端只能补报；
* 复网后按原号补报（允许到达顺序与发生顺序相反），事件按原序归并、按
  请求号幂等重送；随后凭实际签收记录 + H12 有效撤回办理正式送检；
* 借用别条通告（即使它也被撤回）不能给 B13 放行。

本服务把“终端本地日志”和“中央交接板”分开：离线动作只写终端日志并返回
本地回执；同步补报时才落到中央板并生成中央回执。
"""
from __future__ import annotations

import copy
from typing import Any

from app.store import store
from app.services import workbench_common as wb

BOARDS_KEY = wb.BOARDS_KEY
JOURNALS_KEY = wb.JOURNALS_KEY
APPLIED_KEY = wb.APPLIED_EVENTS_KEY

#: 事件归并时的领域顺序（到达顺序可以相反，归并以该顺序 + seq/时间为准）。
EVENT_ORDER = {"signout": 10, "sign_out": 10, "签出": 10,
               "receive": 20, "signin": 20, "sign_in": 20, "签收": 20, "接板": 20,
               "fill": 30, "fill_item": 30, "填写": 30,
               "report": 40, "supplement": 40, "补报": 40}

DEFAULT_ITEMS = [
    {"key": "1", "name": "第一项准备", "label": "核对 B13 浮标编号、关联通告 H12 与签出联",
     "required": True},
    {"key": "2", "name": "第二项准备", "label": "按原号继续填写复测定位与设备状态",
     "required": True},
    {"key": "3", "name": "第三项准备", "label": "整理待复测记录板与送检材料",
     "required": False},
]

CHINESE_NUMERAL = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
                   "七": 7, "八": 8, "九": 9, "十": 10}


class HandoverError(Exception):
    """业务受理失败；路由层统一转成 ``{ok: False, message}``（HTTP 200）。"""

    def __init__(self, message: str, *, receipt: dict[str, Any] | None = None,
                 status_code: int = 200):
        super().__init__(message)
        self.message = message
        self.receipt = receipt
        self.status_code = status_code


# ---------------------------------------------------------------------------
# 状态读取
# ---------------------------------------------------------------------------

def _boards() -> dict[str, dict[str, Any]]:
    return store.kv_get(BOARDS_KEY, default={}) or {}


def _journals() -> dict[str, list[dict[str, Any]]]:
    return store.kv_get(JOURNALS_KEY, default={}) or {}


def _applied() -> dict[str, dict[str, Any]]:
    return store.kv_get(APPLIED_KEY, default={}) or {}


def _now() -> str:
    return wb.now_iso()


def _norm_item_key(item: Any) -> str:
    text = str(item if item is not None else "").strip()
    if text.isdigit():
        return str(int(text))
    for cn, num in CHINESE_NUMERAL.items():
        if f"第{cn}项" in text or text in (cn, f"{cn}"):
            return str(num)
    return text


def _find_item(board: dict[str, Any], item: Any) -> dict[str, Any] | None:
    key = _norm_item_key(item)
    for row in board.get("items", []):
        if str(row.get("key")) == key:
            return row
        if key and key in str(row.get("name", "")):
            return row
    # 允许直接按序号
    if key.isdigit():
        idx = int(key) - 1
        items = board.get("items", [])
        if 0 <= idx < len(items):
            return items[idx]
    return None


def _extract_board_no(payload: dict[str, Any], path_value: str | None = None) -> str:
    if path_value:
        return str(path_value)
    for key in wb.BOARD_NO_KEYS:
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _extract_notice_no(payload: dict[str, Any], board: dict[str, Any] | None = None) -> str:
    for key in wb.NOTICE_NO_KEYS:
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    if board:
        return str(board.get("notice_no") or "")
    return ""


def _extract_buoy_no(payload: dict[str, Any], board: dict[str, Any] | None = None) -> str:
    for key in wb.BUOY_NO_KEYS:
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    if board:
        return str(board.get("buoy_no") or board.get("board_no") or "")
    return ""


def _source(payload: dict[str, Any], context: dict[str, Any] | None) -> wb.RequestSource:
    # 路由层上下文已合并请求体字段、请求头与查询参数；优先使用它。
    return wb.parse_source(context if context is not None else payload)


def _is_offline(payload: dict[str, Any], source: wb.RequestSource) -> bool:
    if source.offline:
        return True
    return wb._truthy(payload.get("offline") or payload.get("is_offline") or payload.get("离线"))


def _new_board(board_no: str, payload: dict[str, Any], source: wb.RequestSource) -> dict[str, Any]:
    items = payload.get("items")
    board_items: list[dict[str, Any]] = []
    if isinstance(items, list) and items:
        for index, raw in enumerate(items, start=1):
            if isinstance(raw, dict):
                item = dict(raw)
                item.setdefault("key", str(index))
                item.setdefault("name", raw.get("name") or f"第{index}项准备")
                item.setdefault("done", False)
                item.setdefault("value", "")
                board_items.append(item)
            else:
                board_items.append({
                    "key": str(index), "name": str(raw), "label": str(raw),
                    "required": index <= 2, "done": False, "value": "",
                    "filled_by": None, "filled_at": None, "receipt_no": None,
                })
    else:
        board_items = copy.deepcopy(DEFAULT_ITEMS)
    designated = str(
        payload.get("designated_terminal") or payload.get("designated")
        or payload.get("successor_terminal") or payload.get("接班台")
        or payload.get("指定接班台") or source.terminal or ""
    )
    origin = str(
        payload.get("origin_terminal") or payload.get("original_terminal")
        or payload.get("predecessor_terminal") or payload.get("原班终端")
        or ("" if source.role in ("successor", "接班") else source.terminal)
    )
    notice_no = _extract_notice_no(payload)
    buoy_no = _extract_buoy_no(payload) or board_no
    return {
        "board_no": board_no,
        "title": str(payload.get("title") or payload.get("name") or f"{board_no} 复测准备单（待复测记录板）"),
        "buoy_no": buoy_no,
        "notice_no": notice_no,
        "designated_terminal": designated,
        "origin_terminal": origin,
        "witness": str(payload.get("witness") or payload.get("见证") or payload.get("field_witness") or "现场交班员"),
        "status": "registered",
        "items": board_items,
        "signout": None,
        "signin": None,
        "fills": [],
        "reports": [],
        "sync_events": [],
        "submission": None,
        "created_at": _now(),
        "updated_at": _now(),
        "version": 1,
    }


# ---------------------------------------------------------------------------
# 板的登记 / 查询
# ---------------------------------------------------------------------------

def create_board(payload: dict[str, Any], context: dict[str, Any] | None = None
                 ) -> tuple[dict[str, Any], dict[str, Any], bool]:
    source = _source(payload, context)
    board_no = _extract_board_no(payload)
    if not board_no:
        raise HandoverError("缺少准备单原号（board_no / 原号 / 准备单号）")

    created = False
    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards.get(board_no)
        if board is None:
            board = _new_board(board_no, payload, source)
            boards[board_no] = board
            created = True
        else:
            # 重送原号 / 重复登记：补全空缺关联信息，不覆盖已发生的交接状态。
            for key in ("notice_no", "buoy_no", "designated_terminal",
                        "origin_terminal", "witness", "title"):
                if not board.get(key) and payload.get(key):
                    board[key] = payload[key]
            board["updated_at"] = _now()
        receipt = wb.record_receipt(
            kind="board_create", module="handover", ref_no=board_no,
            action="登记准备单", ok=True,
            message=(f"复测准备单 {board_no} 已登记，关联通告 {board.get('notice_no') or '—'}，"
                     f"指定接班台 {board.get('designated_terminal') or '—'}")
                    if created else f"复测准备单 {board_no} 已存在，按原号接续办理",
            source=source, result_status=board["status"],
            extra={"board": _public_board(board)},
        )
    return _public_board(board), receipt, created


def list_boards(*, board_no: str | None = None, notice_no: str | None = None,
                terminal: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    boards = list(_boards().values())
    if board_no:
        boards = [b for b in boards if str(b.get("board_no")) == str(board_no)]
    if notice_no:
        boards = [b for b in boards if str(b.get("notice_no")) == str(notice_no)]
    if status:
        boards = [b for b in boards if b.get("status") == status]
    if terminal:
        boards = [b for b in boards
                  if terminal in (b.get("designated_terminal"), b.get("origin_terminal"))
                  or (b.get("signin") or {}).get("terminal") == terminal
                  or (b.get("signout") or {}).get("terminal") == terminal]
    return [_public_board(b) for b in sorted(boards, key=lambda b: b.get("created_at", ""))]


def get_board(board_no: str) -> dict[str, Any] | None:
    board = _boards().get(str(board_no))
    return _public_board(board) if board else None


def _public_board(board: dict[str, Any]) -> dict[str, Any]:
    """对外视图：附带进度与权限摘要，不暴露内部版本噪声。"""
    view = copy.deepcopy(board)
    done = sum(1 for item in view.get("items", []) if item.get("done"))
    view["progress"] = {"done": done, "total": len(view.get("items", []))}
    view["actual_sign_received"] = bool((view.get("signin") or {}).get("receipt_no"))
    view["signout_synced"] = bool((view.get("signout") or {}).get("receipt_no"))
    return view


def terminal_view(terminal: str, board_no: str) -> dict[str, Any]:
    """终端“重开”后读到的本地视角：中央板 + 该终端离线日志归并后的本地状态。"""
    board = _boards().get(str(board_no))
    events = [e for e in _journals().get(str(terminal), []) if e.get("board_no") == str(board_no)]
    local = _reduce_local(board_no, events)
    return {
        "terminal": terminal,
        "board_no": str(board_no),
        "board": _public_board(board) if board else None,
        "local": local,
        "events": events,
        "online": False,
    }


def _reduce_local(board_no: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    """把终端离线事件归并成本地板状态（用于离线重开后继续办理）。"""
    state: dict[str, Any] = {
        "board_no": board_no, "signout": None, "signin": None,
        "fills": [], "done_items": [], "reports": [],
    }
    for event in sorted(events, key=lambda e: (int(e.get("seq") or 0), e.get("occurred_at", ""))):
        etype = str(event.get("type") or event.get("kind") or "")
        payload = event.get("payload") or {}
        if etype in ("signout", "sign_out", "签出"):
            state["signout"] = event.get("local_receipt") or {
                "request_id": event.get("event_id"), "terminal": event.get("terminal"),
                "occurred_at": event.get("occurred_at")}
        elif etype in ("receive", "signin", "sign_in", "签收", "接板"):
            state["signin"] = event.get("local_receipt") or {
                "request_id": event.get("event_id"), "terminal": event.get("terminal"),
                "occurred_at": event.get("occurred_at")}
        elif etype in ("fill", "fill_item", "填写"):
            item_key = _norm_item_key(payload.get("item") or payload.get("item_key") or event.get("item"))
            state["fills"].append({"item": item_key, "value": payload.get("value", ""),
                                    "at": event.get("occurred_at"),
                                    "receipt": event.get("local_receipt")})
            state["done_items"].append(str(item_key))
        elif etype in ("report", "supplement", "补报"):
            state["reports"].append({"message": payload.get("message") or payload.get("note") or "",
                                     "at": event.get("occurred_at")})
    return state


# ---------------------------------------------------------------------------
# 离线终端日志
# ---------------------------------------------------------------------------

def _append_journal(terminal: str, event: dict[str, Any]) -> dict[str, Any]:
    with store.kv_mutate(JOURNALS_KEY, {}) as journals:
        journals.setdefault(terminal, [])
        journals[terminal].append(event)
    return event


def _event_id(payload: dict[str, Any], source: wb.RequestSource, etype: str, board_no: str) -> str:
    return str(payload.get("event_id") or payload.get("request_id") or source.request_id
               or f"{board_no}-{etype}-{source.terminal or 'term'}-{_now()}")


def _already_local_event(terminal: str, event_id: str) -> dict[str, Any] | None:
    for event in _journals().get(str(terminal), []):
        if str(event.get("event_id")) == str(event_id):
            return event
    return None


# ---------------------------------------------------------------------------
# 签出 / 签收 / 填写 / 补报（在线直接入账；离线只写终端日志）
# ---------------------------------------------------------------------------

def sign_out(board_no: str, payload: dict[str, Any], context: dict[str, Any] | None = None
             ) -> dict[str, Any]:
    source = _source(payload, context)
    offline = _is_offline(payload, source)
    bno = str(board_no or _extract_board_no(payload))
    if not bno:
        raise HandoverError("缺少准备单原号（board_no / 原号）")
    event_id = _event_id(payload, source, "signout", bno)

    if offline:
        existing = _already_local_event(source.terminal or payload.get("terminal") or "", event_id)
        terminal = source.terminal or str(payload.get("terminal") or payload.get("终端") or "origin-terminal")
        existing = _already_local_event(terminal, event_id)
        if existing:
            return _offline_response(bno, "signout", existing, duplicated=True)
        # 同一终端对同一板只能签出一次（同 event_id 重送除外）。
        prior = [e for e in _journals().get(terminal, [])
                 if e.get("board_no") == bno and e.get("type") in ("signout", "sign_out", "签出")]
        if prior:
            raise HandoverError(f"准备单 {bno} 已由原班终端 {terminal} 签出，签出联只能签出一次")
        receipt = wb.local_receipt(
            kind="signout", message=f"准备单 {bno} 已在原班终端 {terminal} 离线签出（签出联留存，待复网补报）",
            terminal=terminal, ref_no=bno, action="签出准备单", request_id=event_id,
            extra={"notice_no": _extract_notice_no(payload),
                   "witness": payload.get("witness") or payload.get("见证") or "现场交班员"})
        event = {"event_id": event_id, "board_no": bno, "type": "signout",
                 "terminal": terminal, "seq": int(payload.get("seq") or len(prior) + 1),
                 "occurred_at": payload.get("occurred_at") or _now(),
                 "payload": {k: v for k, v in payload.items() if k != "context"},
                 "local_receipt": receipt, "synced": False}
        _append_journal(terminal, event)
        return {"ok": True, "message": receipt["message"], "mode": "offline_local",
                "sync_state": "pending", "board_no": bno, "receipt": receipt,
                "local": _reduce_local(bno, [event])}

    return _central_signout(bno, payload, source, event_id)


def _central_signout(bno: str, payload: dict[str, Any], source: wb.RequestSource,
                     event_id: str, *, supplement: bool = False,
                     occurred_at: str | None = None) -> dict[str, Any]:
    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards.get(bno)
        if board is None:
            board = _new_board(bno, payload, source)
            boards[bno] = board
        # 幂等：同一请求号重送返回原回执。
        if event_id and board.get("signout") and board["signout"].get("request_id") == event_id:
            receipt = wb.get_receipt(board["signout"]["receipt_no"]) or board["signout"].get("receipt")
            return {"ok": True, "message": f"准备单 {bno} 签出已按原号重送，沿用原回执 {board['signout'].get('receipt_no')}",
                    "mode": "central", "board": _public_board(board), "receipt": receipt,
                    "duplicated": True}
        if board.get("signout") and board["signout"].get("receipt_no"):
            raise HandoverError(f"准备单 {bno} 已有中央签出记录（回执 {board['signout'].get('receipt_no')}），不能重复签出")
        terminal = source.terminal or str(payload.get("terminal") or board.get("origin_terminal") or "origin-terminal")
        receipt = wb.record_receipt(
            kind="signout", module="handover", ref_no=bno, action="签出准备单",
            ok=True, source=source, result_status="signed_out",
            message=(f"准备单 {bno} 签出{'补报入账' if supplement else '已登记'}："
                     f"原班终端 {terminal}，见证 {board.get('witness')}"),
            occurred_at=occurred_at or _now(),
            extra={"supplement": supplement, "event_id": event_id,
                   "notice_no": board.get("notice_no"), "buoy_no": board.get("buoy_no")})
        board["signout"] = {"request_id": event_id, "terminal": terminal,
                            "operator": source.operator or payload.get("operator") or "原班",
                            "occurred_at": occurred_at or _now(),
                            "receipt_no": receipt["receipt_no"], "receipt": receipt,
                            "sync_state": "synced", "supplement": supplement,
                            "slip": {"witness": board.get("witness"),
                                     "签出联": payload.get("slip_no") or payload.get("签出联") or f"QCL-{bno}"}}
        board["origin_terminal"] = board.get("origin_terminal") or terminal
        # 逆序补报时签收可能已先入账：状态只前进不回退。
        if not board.get("signin"):
            board["status"] = "signed_out"
        elif board.get("status") in ("registered", "signed_out"):
            board["status"] = "received"
        board["updated_at"] = _now()
        return {"ok": True, "message": receipt["message"], "mode": "central",
                "board": _public_board(board), "receipt": receipt}


def receive_board(board_no: str, payload: dict[str, Any], context: dict[str, Any] | None = None
                   ) -> dict[str, Any]:
    """指定接班台实际签收接板（同一交接仅一次；其他终端被拒）。"""
    source = _source(payload, context)
    offline = _is_offline(payload, source)
    bno = str(board_no or _extract_board_no(payload))
    if not bno:
        raise HandoverError("缺少准备单原号（board_no / 原号）")
    terminal = source.terminal or str(payload.get("terminal") or payload.get("终端") or "")
    if not terminal:
        raise HandoverError("签收必须携带值班终端编号（terminal / 终端），用于核验指定接班台")
    event_id = _event_id(payload, source, "receive", bno)

    if offline:
        existing = _already_local_event(terminal, event_id)
        if existing:
            return _offline_response(bno, "receive", existing, duplicated=True)
        board = _boards().get(bno)
        designated = str(payload.get("designated_terminal") or payload.get("接班台")
                         or (board or {}).get("designated_terminal") or "")
        if designated and terminal != designated:
            receipt = wb.record_receipt(
                kind="receive_rejected", module="handover", ref_no=bno, action="签收接板",
                ok=False, source=source,
                message=(f"终端 {terminal} 不是交接 {bno} 的指定接班台 {designated}；"
                         "同一交接仅指定接班台可实际签收一次，其他终端只可补报"),
                extra={"gate": "designated_terminal", "designated_terminal": designated})
            raise HandoverError(
                f"终端 {terminal} 不是指定接班台 {designated}，无权实际签收；其他终端只可补报",
                receipt=receipt)
        prior = [e for e in _journals().get(terminal, [])
                 if e.get("board_no") == bno and e.get("type") in ("receive", "signin", "sign_in", "签收", "接板")]
        if prior:
            raise HandoverError(f"交接 {bno} 已在指定接班台 {terminal} 实际签收，不能再领一次")
        # 其他终端若已在自己的日志里尝试过，也由上面的 designation 闸门拦截；
        # 中央已签收（已复网）则离线签收无意义。
        central = _boards().get(bno)
        if central and (central.get("signin") or {}).get("receipt_no"):
            raise HandoverError(f"交接 {bno} 已完成实际签收（回执 {central['signin']['receipt_no']}），不能再领一次")
        receipt = wb.local_receipt(
            kind="receive",
            message=f"指定接班台 {terminal} 已对 {bno} 实际签收接板（离线留存，复网后以此签收接续）",
            terminal=terminal, ref_no=bno, action="签收接板", request_id=event_id,
            extra={"designated_terminal": designated or terminal})
        event = {"event_id": event_id, "board_no": bno, "type": "receive",
                 "terminal": terminal, "seq": int(payload.get("seq") or 20),
                 "occurred_at": payload.get("occurred_at") or _now(),
                 "payload": dict(payload), "local_receipt": receipt, "synced": False}
        _append_journal(terminal, event)
        return {"ok": True, "message": receipt["message"], "mode": "offline_local",
                "sync_state": "pending", "board_no": bno, "receipt": receipt,
                "designated_terminal": designated or terminal,
                "local": _reduce_local(bno, [event])}

    return _central_receive(bno, payload, source, terminal, event_id)


def _central_receive(bno: str, payload: dict[str, Any], source: wb.RequestSource,
                     terminal: str, event_id: str, *, supplement: bool = False,
                     occurred_at: str | None = None) -> dict[str, Any]:
    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards.get(bno)
        if board is None:
            board = _new_board(bno, payload, source)
            boards[bno] = board
        designated = board.get("designated_terminal") or str(
            payload.get("designated_terminal") or payload.get("接班台") or "")
        if designated and terminal != designated:
            receipt = wb.record_receipt(
                kind="receive_rejected", module="handover", ref_no=bno, action="签收接板",
                ok=False, source=source,
                message=(f"终端 {terminal} 不是交接 {bno} 的指定接班台 {designated}；"
                         "同一交接仅指定接班台可实际签收一次，其他终端只可补报"),
                extra={"gate": "designated_terminal", "designated_terminal": designated})
            raise HandoverError(
                f"终端 {terminal} 不是指定接班台 {designated}，无权实际签收；其他终端只可补报",
                receipt=receipt)
        if event_id and board.get("signin") and board["signin"].get("request_id") == event_id:
            receipt = wb.get_receipt(board["signin"]["receipt_no"]) or board["signin"].get("receipt")
            return {"ok": True, "message": f"交接 {bno} 签收按原号重送，沿用原回执 {board['signin'].get('receipt_no')}",
                    "mode": "central", "board": _public_board(board), "receipt": receipt,
                    "duplicated": True}
        if (board.get("signin") or {}).get("receipt_no"):
            raise HandoverError(
                f"交接 {bno} 已在指定接班台 {board['signin'].get('terminal')} 实际签收"
                f"（回执 {board['signin'].get('receipt_no')}），不能再领一次")
        if not board.get("designated_terminal"):
            board["designated_terminal"] = terminal
        receipt = wb.record_receipt(
            kind="receive", module="handover", ref_no=bno, action="签收接板",
            ok=True, source=source, result_status="received",
            message=(f"指定接班台 {terminal} 对 {bno} 实际签收{'补报入账' if supplement else ''}："
                     "取得待复测记录板，可按原号填写准备项"),
            occurred_at=occurred_at or _now(),
            extra={"supplement": supplement, "event_id": event_id,
                   "designated_terminal": board["designated_terminal"]})
        board["signin"] = {"request_id": event_id, "terminal": terminal,
                           "operator": source.operator or payload.get("operator") or "接班人",
                           "occurred_at": occurred_at or _now(),
                           "receipt_no": receipt["receipt_no"], "receipt": receipt,
                           "sync_state": "synced", "supplement": supplement}
        board["status"] = "received" if board.get("status") in ("registered", "signed_out") else board["status"]
        board["updated_at"] = _now()
        return {"ok": True, "message": receipt["message"], "mode": "central",
                "board": _public_board(board), "receipt": receipt}


def fill_item(board_no: str, item: Any, payload: dict[str, Any],
              context: dict[str, Any] | None = None) -> dict[str, Any]:
    source = _source(payload, context)
    offline = _is_offline(payload, source)
    bno = str(board_no or _extract_board_no(payload))
    terminal = source.terminal or str(payload.get("terminal") or payload.get("终端") or "")
    item_key = _norm_item_key(item if item is not None else payload.get("item"))
    value = str(payload.get("value") or payload.get("content") or payload.get("填写内容") or "")
    if not item_key:
        raise HandoverError("缺少准备项编号（item，如 1 / 第一项）")
    event_id = _event_id(payload, source, "fill", bno)

    if offline:
        if not terminal:
            raise HandoverError("填写准备项必须携带值班终端编号")
        board = _boards().get(bno)
        local = _reduce_local(bno, [e for e in _journals().get(terminal, [])
                                     if e.get("board_no") == bno])
        if not local["signin"]:
            raise HandoverError(f"接班台 {terminal} 尚未对 {bno} 实际签收，不能填写准备项")
        existing = _already_local_event(terminal, event_id)
        if existing:
            return _offline_response(bno, "fill", existing, duplicated=True)
        if board is not None and board.get("designated_terminal") and terminal != board["designated_terminal"]:
            raise HandoverError(f"终端 {terminal} 不是指定接班台 {board['designated_terminal']}，不能填写准备项")
        receipt = wb.local_receipt(
            kind="fill", message=f"准备单 {bno} 第 {item_key} 项准备已在 {terminal} 离线填写并留存",
            terminal=terminal, ref_no=bno, action="填写准备项", request_id=event_id,
            extra={"item": item_key, "value": value})
        event = {"event_id": event_id, "board_no": bno, "type": "fill",
                 "terminal": terminal, "seq": int(payload.get("seq") or 30),
                 "occurred_at": payload.get("occurred_at") or _now(),
                 "item": item_key,
                 "payload": {"item": item_key, "value": value, **{k: v for k, v in payload.items()
                                                                   if k not in ("item", "value")}},
                 "local_receipt": receipt, "synced": False}
        _append_journal(terminal, event)
        local = _reduce_local(bno, [e for e in _journals().get(terminal, []) if e.get("board_no") == bno])
        return {"ok": True, "message": receipt["message"], "mode": "offline_local",
                "sync_state": "pending", "board_no": bno, "receipt": receipt,
                "local": local}

    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards.get(bno)
        if board is None:
            raise HandoverError(f"准备单 {bno} 不存在，请先登记或接板")
        if not (board.get("signin") or {}).get("receipt_no"):
            raise HandoverError(f"准备单 {bno} 尚未在指定接班台实际签收，不能填写准备项")
        item_row = _find_item(board, item_key)
        if item_row is None:
            raise HandoverError(f"准备单 {bno} 没有第 {item_key} 项准备")
        if event_id and item_row.get("receipt_no") and item_row.get("request_id") == event_id:
            receipt = wb.get_receipt(item_row["receipt_no"])
            return {"ok": True, "message": f"第 {item_key} 项按原请求号重送，沿用原回执",
                    "mode": "central", "board": _public_board(board), "receipt": receipt,
                    "duplicated": True}
        item_row["done"] = True
        item_row["value"] = value
        item_row["filled_by"] = terminal or (board.get("signin") or {}).get("terminal")
        item_row["filled_at"] = _now()
        item_row["request_id"] = event_id
        receipt = wb.record_receipt(
            kind="fill", module="handover", ref_no=bno, action=f"填写{item_row.get('name') or item_key}",
            ok=True, source=source, result_status="in_progress",
            message=f"准备单 {bno} 的{item_row.get('name') or ('第'+str(item_key)+'项')}已填写：{value or '（无文字）'}",
            extra={"item": item_key, "value": value, "event_id": event_id})
        item_row["receipt_no"] = receipt["receipt_no"]
        board["fills"].append({"item": item_key, "value": value, "terminal": item_row["filled_by"],
                               "at": item_row["filled_at"], "receipt_no": receipt["receipt_no"]})
        done_count = sum(1 for it in board["items"] if it.get("done"))
        board["status"] = "in_progress" if done_count < len(board["items"]) else "ready"
        board["updated_at"] = _now()
        return {"ok": True, "message": receipt["message"], "mode": "central",
                "board": _public_board(board), "receipt": receipt}


def supplement_report(board_no: str, payload: dict[str, Any],
                      context: dict[str, Any] | None = None) -> dict[str, Any]:
    """其他终端的补报：只留报告，不授予签收/送检权限。"""
    source = _source(payload, context)
    bno = str(board_no or _extract_board_no(payload))
    terminal = source.terminal or str(payload.get("terminal") or payload.get("终端") or "other-terminal")
    message_text = str(payload.get("message") or payload.get("note") or payload.get("内容") or "终端补报交接情况")
    event_id = _event_id(payload, source, "report", bno)
    offline = _is_offline(payload, source)
    if offline:
        receipt = wb.local_receipt(kind="report", message=f"终端 {terminal} 对 {bno} 补报（离线留存）：{message_text}",
                                    terminal=terminal, ref_no=bno, action="补报", request_id=event_id)
        event = {"event_id": event_id, "board_no": bno, "type": "report", "terminal": terminal,
                 "seq": int(payload.get("seq") or 90), "occurred_at": payload.get("occurred_at") or _now(),
                 "payload": {"message": message_text}, "local_receipt": receipt, "synced": False}
        _append_journal(terminal, event)
        return {"ok": True, "message": receipt["message"], "mode": "offline_local",
                "sync_state": "pending", "receipt": receipt}
    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards.get(bno)
        if board is None:
            board = _new_board(bno, payload, source)
            boards[bno] = board
        receipt = wb.record_receipt(
            kind="report", module="handover", ref_no=bno, action="补报", ok=True, source=source,
            message=f"终端 {terminal} 对准备单 {bno} 补报：{message_text}（补报不授予签收/送检权限）",
            extra={"event_id": event_id, "grants_permission": False})
        board["reports"].append({"terminal": terminal, "message": message_text,
                                 "at": _now(), "receipt_no": receipt["receipt_no"]})
        board["updated_at"] = _now()
        return {"ok": True, "message": receipt["message"], "mode": "central",
                "board": _public_board(board), "receipt": receipt}


def _offline_response(bno: str, etype: str, event: dict[str, Any], *, duplicated: bool) -> dict[str, Any]:
    receipt = event.get("local_receipt") or {}
    return {"ok": True,
            "message": f"离线事件按原请求号重送，沿用本地回执 {receipt.get('receipt_no')}",
            "mode": "offline_local", "sync_state": "pending", "board_no": bno,
            "receipt": receipt, "duplicated": duplicated, "event_id": event.get("event_id")}


# ---------------------------------------------------------------------------
# 复网补报同步（支持逆序到达、按原序归并、按事件号幂等）
# ---------------------------------------------------------------------------

def sync_events(board_no: str, payload: dict[str, Any], context: dict[str, Any] | None = None
                ) -> dict[str, Any]:
    source = _source(payload, context)
    bno = str(board_no or _extract_board_no(payload))
    if not bno:
        raise HandoverError("缺少准备单原号（board_no / 原号）")

    events = payload.get("events")
    if not isinstance(events, list) or not events:
        # 未显式给事件：把指定终端（或全部终端）在该板上的离线日志全部取出。
        journals = _journals()
        terminal = source.terminal or str(payload.get("terminal") or "")
        collected: list[dict[str, Any]] = []
        for term, evs in journals.items():
            if terminal and term != terminal:
                continue
            for ev in evs:
                if ev.get("board_no") == bno and not ev.get("synced"):
                    collected.append(ev)
        events = collected
    if not events:
        return {"ok": True, "message": f"准备单 {bno} 没有待补报的离线事件",
                "board": get_board(bno), "results": [], "receipts": []}

    # 归一化 + 排序：逆序到达也按 领域顺序/seq/发生时间 归并。
    normalized = []
    for raw in events:
        if not isinstance(raw, dict):
            continue
        etype = str(raw.get("type") or raw.get("kind") or raw.get("event_type") or "")
        event_id = str(raw.get("event_id") or raw.get("request_id") or raw.get("id") or "")
        normalized.append({
            "type": etype,
            "event_id": event_id,
            "terminal": str(raw.get("terminal") or raw.get("source_terminal") or source.terminal or ""),
            "seq": int(raw.get("seq") or EVENT_ORDER.get(etype, 50)),
            "occurred_at": raw.get("occurred_at") or raw.get("created_at") or _now(),
            "payload": raw.get("payload") if isinstance(raw.get("payload"), dict) else raw,
            "local_receipt": raw.get("local_receipt"),
        })
    normalized.sort(key=lambda e: (e["seq"], EVENT_ORDER.get(e["type"], 50), e["occurred_at"]))

    applied = _applied()
    results: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    batch_ids: set[str] = set()
    for event in normalized:
        eid = event["event_id"] or f"{bno}-{event['type']}-{event['occurred_at']}"
        batch_ids.add(eid)
        if eid in applied:
            old = applied[eid]
            results.append({"event_id": eid, "type": event["type"], "ok": True,
                            "duplicated": True, "message": "事件已补报，按原号幂等沿用",
                            "receipt_no": old.get("receipt_no")})
            if old.get("receipt"):
                receipts.append(old["receipt"])
            continue
        # 每条事件各自走与在线一致的处理（内部独立事务），避免长事务嵌套。
        result = _apply_synced_event(bno, event, source)
        results.append({"event_id": eid, "type": event["type"], **{
            k: v for k, v in result.items() if k in ("ok", "message", "receipt_no")}})
        if result.get("receipt"):
            receipts.append(result["receipt"])
        applied[eid] = {"receipt_no": result.get("receipt_no"),
                        "receipt": result.get("receipt"),
                        "applied_at": _now(),
                        "rejected": None if result.get("ok") else result.get("message")}
    store.kv_set(APPLIED_KEY, applied)

    # 只把本批实际归并（含幂等重送）的终端日志事件标记为已同步；
    # 未包含在本批里的离线事件（如尚未补报的填写项）保持 pending。
    journals = _journals()
    for evs in journals.values():
        for ev in evs:
            if (ev.get("board_no") == bno and not ev.get("synced")
                    and str(ev.get("event_id", "")) in batch_ids):
                ev["synced"] = True
                ev["synced_at"] = _now()
    store.kv_set(JOURNALS_KEY, journals)

    board = get_board(bno)
    ok_all = all(r.get("ok", True) for r in results)
    return {
        "ok": ok_all,
        "message": (f"准备单 {bno} 的 {len(results)} 条交接事件已按原序补报归并"
                    f"（逆序重送已按原号幂等处理）" if results else "无事件"),
        "board": board, "results": results, "receipts": receipts,
    }


def _apply_synced_event(bno: str, event: dict[str, Any], source: wb.RequestSource) -> dict[str, Any]:
    """把一条离线事件补报应用到中央板；复用在线处理的同一套规则。

    关键：补报重放必须走中央入账路径，因此要剥掉原始事件载荷里残留的
    ``offline=True`` 标记（终端离线接口会写入该标记），否则填写/补报的
    公开处理会再次进入离线分支并命中本地去重，永远落不到中央板。
    """
    etype = event["type"]
    payload = dict(event["payload"] or {})
    payload.setdefault("terminal", event["terminal"])
    payload.setdefault("request_id", event["event_id"])
    payload.setdefault("occurred_at", event["occurred_at"])
    # 强制中央重放：清除离线标记与中文离线键。
    payload["offline"] = False
    payload["is_offline"] = False
    payload["离线"] = False
    ctx = {"headers": {}, "query": {},
           **{k: v for k, v in payload.items() if isinstance(k, str)},
           "offline": False, "request_id": event["event_id"]}
    synced_source = wb.RequestSource(
        terminal=event["terminal"], channel="offline-supplement",
        operator=str(payload.get("operator") or ""), role=str(payload.get("role") or ""),
        request_id=event["event_id"], offline=True)
    try:
        if etype in ("signout", "sign_out", "签出"):
            result = _central_signout(bno, payload, synced_source, event["event_id"],
                                      supplement=True, occurred_at=event["occurred_at"])
        elif etype in ("receive", "signin", "sign_in", "签收", "接板"):
            result = _central_receive(bno, payload, synced_source, event["terminal"],
                                      event["event_id"], supplement=True,
                                      occurred_at=event["occurred_at"])
        elif etype in ("fill", "fill_item", "填写"):
            item = (payload.get("item") or payload.get("item_key")
                    or event.get("item") or 1)
            result = fill_item(bno, item, payload, context=ctx)
            # 补报的填写是对离线动作的中央入账，回执补上补报来源标记。
            if result.get("receipt") and result["receipt"].get("kind") == "fill":
                result["receipt"]["supplement"] = True
                result["receipt"]["sync_state"] = "synced"
        elif etype in ("report", "supplement", "补报"):
            result = supplement_report(bno, payload, context=ctx)
        else:
            return {"ok": False, "message": f"未知交接事件类型：{etype}", "receipt_no": None}
        receipt = result.get("receipt") or {}
        return {"ok": bool(result.get("ok", True)), "message": result.get("message", ""),
                "receipt_no": receipt.get("receipt_no"), "receipt": receipt}
    except HandoverError as exc:
        return {"ok": False, "message": exc.message,
                "receipt_no": (exc.receipt or {}).get("receipt_no"), "receipt": exc.receipt}


def supplement_one(board_no: str, payload: dict[str, Any],
                  context: dict[str, Any] | None = None) -> dict[str, Any]:
    """单条补报：把一次原始交接请求（签出/签收/填写/补报）按原号补报入账。"""
    etype = str(payload.get("type") or payload.get("kind") or payload.get("event_type") or "")
    event = {
        "type": etype,
        "event_id": str(payload.get("event_id") or payload.get("request_id") or wb.parse_source(context).request_id),
        "terminal": str(payload.get("terminal") or wb.parse_source(context).terminal or ""),
        "seq": int(payload.get("seq") or EVENT_ORDER.get(etype, 50)),
        "occurred_at": payload.get("occurred_at") or _now(),
        "payload": payload,
    }
    return sync_events(board_no, {"events": [event]}, context)


# ---------------------------------------------------------------------------
# 正式送检：实际签收 + H12 有效撤回 + 禁止借用别条通告
# ---------------------------------------------------------------------------

def submit_inspection(board_no: str, payload: dict[str, Any],
                      context: dict[str, Any] | None = None,
                      position_service: Any = None, notice_service: Any = None) -> dict[str, Any]:
    source = _source(payload, context)
    bno = str(board_no or _extract_board_no(payload))
    board = _boards().get(bno)
    if board is None:
        raise HandoverError(f"准备单 {bno} 不存在，请先按原号接板")

    signin = board.get("signin") or {}
    if not signin.get("receipt_no"):
        raise HandoverError(
            f"准备单 {bno} 尚无指定接班台的实际签收记录；离线签收须先复网补报入中央，"
            "不能只提交等待联网的申请")
    if signin.get("sync_state") != "synced":
        raise HandoverError(f"准备单 {bno} 的实际签收尚未补报完成，不能办理正式送检")

    linked_notice = str(board.get("notice_no") or "")
    requested_notice = _extract_notice_no(payload) or linked_notice
    if not linked_notice:
        raise HandoverError(f"准备单 {bno} 未关联航行通告编号（H12），无法核验撤回处置")

    # 核心隔离规则：只能使用本准备单关联的那条通告的有效撤回；
    # 显式借调别条通告（哪怕它也撤回了）一律拒绝。
    if requested_notice != linked_notice:
        borrowed = wb.find_effective_withdrawal(requested_notice)
        hint = f"（别条通告 {requested_notice} 确有有效撤回回执 {borrowed['receipt_no']}）" if borrowed else ""
        reject = wb.record_receipt(
            kind="submit_inspection_rejected", module="handover", ref_no=bno,
            action="正式送检", ok=False, source=source,
            message=(f"准备单 {bno} 关联的是通告 {linked_notice} 的有效撤回处置；"
                     f"不得借用别条通告 {requested_notice} 的撤回为 B13 放行送检{hint}"),
            extra={"gate": "notice_link_mismatch", "linked_notice": linked_notice,
                   "requested_notice": requested_notice, "effective": False})
        raise HandoverError(
            f"另一条通告 {requested_notice} 的撤回不能给 B13（准备单 {bno}）放行送检；"
            f"必须按关联通告 {linked_notice} 的有效撤回处置办理",
            receipt=reject)

    effective_wd = wb.find_effective_withdrawal(linked_notice)
    if effective_wd is None:
        reqs = wb.list_withdrawal_requests(linked_notice)
        detail = "；".join(f"{r.get('receipt_no')}={('有效' if r.get('effective') else '无效/被拒')}"
                           for r in reqs) or "无撤回请求"
        reject = wb.record_receipt(
            kind="submit_inspection_rejected", module="handover", ref_no=bno,
            action="正式送检", ok=False, source=source,
            message=f"通告 {linked_notice} 暂无有效撤回处置（两个撤回请求回查：{detail}），不能为 B13 放行",
            extra={"gate": "no_effective_withdrawal", "withdrawals": [r.get("receipt_no") for r in reqs],
                   "effective": False})
        raise HandoverError(f"通告 {linked_notice} 没有有效撤回处置，不能办理 B13 正式送检",
                            receipt=reject)

    # 定位记录沿用原样工作台：找到 B13 浮标定位登记，走原“提交确认”动作。
    buoy_no = _extract_buoy_no(payload, board)
    position_entry = None
    if position_service is not None:
        for row in store.rows(position_service.MODULE):
            if str(row.get(position_service.LIST_FIELDS[0], "")) == str(buoy_no):
                position_entry = row
                break
        if position_entry is None:
            values = payload.get("position_values") if isinstance(payload.get("position_values"), dict) else None
            values = values or {
                "浮标编号": buoy_no,
                "当前经度": payload.get("longitude") or "待复测",
                "当前纬度": payload.get("latitude") or "待复测",
                "定位时间": _now()[:10],
            }
            created, missing, _reg_receipt = position_service.create_entry(values, context)
            if missing:
                raise HandoverError(f"B13 浮标定位登记缺少必填字段：{'、'.join(missing)}")
            position_entry = created
        pos_id = position_entry["id"]
        pos_entry, pos_message, pos_receipt = position_service.run_action(
            pos_id, "提交确认", context)
        if pos_entry is None:
            raise HandoverError(pos_message or "浮标定位提交确认失败")
    else:  # pragma: no cover - 路由总会注入服务
        pos_entry = None
        pos_receipt = None

    with store.kv_mutate(BOARDS_KEY, {}) as boards:
        board = boards[bno]
        submission = {
            "status": "submitted",
            "buoy_no": buoy_no,
            "notice_no": linked_notice,
            "effective_withdrawal_receipt": effective_wd["receipt_no"],
            "signin_receipt": signin.get("receipt_no"),
            "position_id": pos_entry.get("id") if pos_entry else None,
            "position_receipt_no": (pos_receipt or {}).get("receipt_no"),
            "position_status": (pos_entry or {}).get("status"),
            "submitted_at": _now(),
            "source_terminal": source.terminal or signin.get("terminal"),
        }
        board["submission"] = submission
        board["status"] = "submitted"
        board["updated_at"] = _now()
        receipt = wb.record_receipt(
            kind="submit_inspection", module="handover", ref_no=bno, action="正式送检",
            ok=True, source=source, result_status="submitted",
            message=(f"B13 复测准备单 {bno} 已凭指定接班台 {signin.get('terminal')} 的实际签收"
                     f"（回执 {signin.get('receipt_no')}）与通告 {linked_notice} 的有效撤回处置"
                     f"（回执 {effective_wd['receipt_no']}）办理正式送检；"
                     f"浮标定位 {buoy_no} 工作台状态：{(pos_entry or {}).get('status')}"),
            extra={"submission": submission,
                   "linked_notice": linked_notice,
                   "withdrawal_receipt_no": effective_wd["receipt_no"],
                   "signin_receipt_no": signin.get("receipt_no"),
                   "position_receipt_no": (pos_receipt or {}).get("receipt_no")})
        board["submission"]["receipt_no"] = receipt["receipt_no"]
        return {"ok": True, "message": receipt["message"], "board": _public_board(board),
                "entry": pos_entry, "position": pos_entry, "receipt": receipt,
                "submission": board["submission"]}
