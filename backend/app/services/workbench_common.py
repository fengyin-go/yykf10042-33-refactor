"""航行通告 / 浮标定位共用工作台的统一受理规则。

登记（POST /api/{module}）与动作（POST /api/{module}/{id}/actions）过去各写
一遍受理与回执适配；这里把两件事的共用规则收拢到一处：

1. ``parse_source`` —— 统一解析“请求来源”（值班终端、渠道、值班员、班次、
   幂等请求号、是否离线），兼容请求体字段、请求头与查询参数里的多种写法；
2. ``record_receipt`` —— 统一“办理回执”的落库写法（回执号、业务原号、动作、
   受理结果、有效处置标记、来源快照、时间序），所有回执都可按回执号或业务
   原号回查；
3. 受理闸门（如 H12 同一通告的重复撤回）与回执写入配合，登记和动作走同一套
   受理/回执写法，响应契约仍是 ``{ok, message, entry}``，原按钮与原字段不变。

回执与交接板统一存放在 SQLite 的 ``kv`` 表中（见 :mod:`app.store`），
标准登记/动作在模块写事务内复用同一连接写入，保证“业务记录 + 回执”同提交。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.store import store

RECEIPTS_KEY = "workbench.receipts"
BOARDS_KEY = "workbench.boards"
JOURNALS_KEY = "workbench.terminal_journals"
APPLIED_EVENTS_KEY = "workbench.applied_events"
SYNC_LOG_KEY = "workbench.sync_log"

#: 请求来源字段的各种别名（请求体 / 查询参数 / 嵌套 source 都可能用到）。
TERMINAL_KEYS = (
    "terminal", "terminal_id", "terminalId", "terminal_no", "source_terminal",
    "terminal_code", "station", "台号", "终端", "终端编号", "值班终端",
    "接班台", "指定接班台", "原班终端",
)
CHANNEL_KEYS = ("channel", "request_source", "source_channel", "来源渠道", "渠道")
OPERATOR_KEYS = ("operator", "operator_name", "clerk", "值班员", "经办人", "交班员", "操作人")
ROLE_KEYS = ("role", "shift_role", "shift", "班次", "角色", "班别")
REQUEST_ID_KEYS = (
    "request_id", "requestId", "idempotency_key", "idempotencyKey",
    "event_id", "eventId", "req_id", "请求号", "请求编号", "幂等号", "事件号",
)
OFFLINE_KEYS = ("offline", "is_offline", "isOffline", "local_only", "localOnly", "离线", "断网")
BOARD_NO_KEYS = (
    "board_no", "boardNo", "board_id", "prep_no", "preparation_no", "order_no",
    "原号", "准备单号", "准备单编号", "记录板号", "板号",
)
NOTICE_NO_KEYS = ("notice_no", "noticeNo", "notice_id", "通告编号", "通告号", "关联通告", "notice_ref")
BUOY_NO_KEYS = ("buoy_no", "buoyNo", "buoy_id", "浮标编号", "浮标号")

#: 回执里用于回查的业务原号别名。
REF_KEYS = ("ref_no", "refNo", "business_no", "businessNo", "ref", "原号", "业务原号", "编号")


def now_iso() -> str:
    """统一的本地时间戳写法（秒级，带 T 分隔）。"""
    return datetime.now().replace(microsecond=0).isoformat()


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on", "离线", "是", "真")


def _pick(ctx: dict[str, Any], keys: tuple[str, ...], default: str = "") -> str:
    for key in keys:
        if key in ctx and ctx[key] not in (None, ""):
            value = ctx[key]
            if isinstance(value, dict):
                # 嵌套来源对象里再找一次常见键。
                for sub in TERMINAL_KEYS + OPERATOR_KEYS + ROLE_KEYS + REQUEST_ID_KEYS:
                    if sub in value and value[sub] not in (None, ""):
                        return str(value[sub])
                continue
            return str(value)
    return default


def _header(ctx: dict[str, Any], *names: str) -> str:
    headers = ctx.get("headers") or {}
    if isinstance(headers, dict):
        lowered = {str(k).lower(): v for k, v in headers.items()}
        for name in names:
            if lowered.get(name.lower()) not in (None, ""):
                return str(lowered[name.lower()])
    return ""


@dataclass
class RequestSource:
    """一次请求的来源快照；所有字段都可有可无，但写法统一。"""

    terminal: str = ""
    channel: str = ""
    operator: str = ""
    role: str = ""
    request_id: str = ""
    offline: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "terminal": self.terminal,
            "channel": self.channel,
            "operator": self.operator,
            "role": self.role,
            "request_id": self.request_id,
            "offline": self.offline,
            # 中文别名一并写出，便于验收按任意一种键回查。
            "请求来源": self.channel or ("terminal-local" if self.offline else "central-workbench"),
            "终端": self.terminal,
            "终端编号": self.terminal,
            "值班员": self.operator,
            "班次角色": self.role,
            "请求号": self.request_id,
            "离线": self.offline,
        }


def parse_source(context: dict[str, Any] | None) -> RequestSource:
    """从路由层汇总的上下文里解析请求来源。

    上下文通常由 ``build_context`` 生成，包含请求体（含额外字段）、请求头与
    查询参数；请求体里的 ``source`` 也可以是一个嵌套对象。
    """
    ctx = dict(context or {})
    nested = ctx.get("source")
    if isinstance(nested, dict):
        for key, value in nested.items():
            ctx.setdefault(key, value)
    elif isinstance(nested, str) and nested.strip():
        ctx.setdefault("channel", nested.strip())

    terminal = _pick(ctx, TERMINAL_KEYS) or _header(ctx, "x-terminal-id", "x-terminal", "x-station-id")
    request_id = _pick(ctx, REQUEST_ID_KEYS) or _header(
        ctx, "x-request-id", "x-idempotency-key", "x-event-id")
    offline = _truthy(_pick(ctx, OFFLINE_KEYS)) or _truthy(
        _header(ctx, "x-offline", "x-local-only"))
    channel = _pick(ctx, CHANNEL_KEYS) or _header(ctx, "x-request-source", "x-channel")
    if offline and not channel:
        channel = "terminal-local"
    return RequestSource(
        terminal=terminal,
        channel=channel or "central-workbench",
        operator=_pick(ctx, OPERATOR_KEYS) or _header(ctx, "x-operator"),
        role=_pick(ctx, ROLE_KEYS) or _header(ctx, "x-shift-role"),
        request_id=request_id,
        offline=offline,
        raw={k: v for k, v in ctx.items() if k not in ("headers", "query")},
    )


def build_context(
    *,
    request: Any = None,
    payload: Any = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把 Request / Pydantic 载荷 / 额外字段汇成一个上下文字典。"""
    ctx: dict[str, Any] = {}
    if request is not None:
        try:
            ctx["headers"] = dict(request.headers)
            ctx["query"] = dict(request.query_params)
        except Exception:  # pragma: no cover - 测试直接传 dict 时不会走到
            pass
    if payload is not None:
        if hasattr(payload, "model_dump"):
            ctx.update(payload.model_dump(exclude_unset=True))
            extra_fields = getattr(payload, "model_extra", None)
            if extra_fields:
                ctx.update(extra_fields)
        elif isinstance(payload, dict):
            ctx.update(payload)
    if extra:
        ctx.update(extra)
    return ctx


# ---------------------------------------------------------------------------
# 回执台账
# ---------------------------------------------------------------------------

def _load_list(key: str) -> list[dict[str, Any]]:
    value = store.kv_get(key, default=[])
    return list(value or [])


def _save_list(key: str, rows: list[dict[str, Any]]) -> None:
    store.kv_set(key, rows)


def list_receipts(
    *,
    ref_no: str | None = None,
    module: str | None = None,
    action: str | None = None,
    kind: str | None = None,
    request_id: str | None = None,
    receipt_no: str | None = None,
    terminal: str | None = None,
    ok: bool | None = None,
    effective: bool | None = None,
) -> list[dict[str, Any]]:
    """按任意回执维度过滤；空条件返回全部（按受理先后）。"""
    rows = _load_list(RECEIPTS_KEY)

    def match(row: dict[str, Any]) -> bool:
        if receipt_no is not None and str(row.get("receipt_no", "")) != str(receipt_no):
            return False
        if request_id is not None and str(row.get("request_id", "")) != str(request_id):
            return False
        if module is not None and str(row.get("module", "")) != str(module):
            return False
        if action is not None and str(row.get("action", "")) != str(action):
            return False
        if kind is not None and str(row.get("kind", "")) != str(kind):
            return False
        if ref_no is not None:
            candidates = [row.get("ref_no"), row.get("ref"), row.get("业务原号"),
                          row.get("board_no"), row.get("notice_no"), row.get("buoy_no")]
            if str(ref_no) not in {str(c) for c in candidates if c not in (None, "")}:
                # 兼容“编号出现在关联对象里”的回执。
                related = row.get("related") or {}
                if str(ref_no) not in json.dumps(related, ensure_ascii=False):
                    return False
        if terminal is not None:
            src = row.get("source") or {}
            term = row.get("terminal") or src.get("terminal") or src.get("终端")
            if str(term or "") != str(terminal):
                return False
        if ok is not None and bool(row.get("ok")) != ok:
            return False
        if effective is not None and bool(row.get("effective")) != effective:
            return False
        return True

    return [row for row in rows if match(row)]


def get_receipt(receipt_no: str) -> dict[str, Any] | None:
    for row in _load_list(RECEIPTS_KEY):
        if str(row.get("receipt_no")) == str(receipt_no):
            return row
    return None


def find_receipt_by_request_id(request_id: str) -> dict[str, Any] | None:
    if not request_id:
        return None
    for row in _load_list(RECEIPTS_KEY):
        if str(row.get("request_id", "")) == str(request_id):
            return row
    return None


def make_receipt_no(seq: int) -> str:
    return f"RCV-{datetime.now().strftime('%Y%m%d')}-{seq:06d}"


def record_receipt(
    *,
    kind: str,
    message: str,
    ok: bool,
    module: str = "",
    entity_id: int | str | None = None,
    ref_no: str | None = None,
    action: str | None = None,
    source: RequestSource | dict[str, Any] | None = None,
    result_status: str | None = None,
    effective: bool | None = None,
    receipt_no: str | None = None,
    request_id: str | None = None,
    scope: str = "central",
    sync_state: str = "synced",
    occurred_at: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一写一条办理回执并返回回执对象。

    在模块写事务内调用时复用当前 sqlite 连接，与业务记录同提交；否则自行
    开一个短事务。回执对象同时带英文键和中文别名，便于验收回查。
    """
    if isinstance(source, RequestSource):
        source_dict = source.to_dict()
        src_terminal = source.terminal
        src_request_id = source.request_id
        src_offline = source.offline
    elif isinstance(source, dict):
        source_dict = source
        src_terminal = str(source.get("terminal") or source.get("终端") or "")
        src_request_id = str(source.get("request_id") or source.get("请求号") or "")
        src_offline = bool(source.get("offline") or source.get("离线"))
    else:
        source_dict = {}
        src_terminal = ""
        src_request_id = ""
        src_offline = False

    rows = _load_list(RECEIPTS_KEY)
    seq = len(rows) + 1
    rid = receipt_no or make_receipt_no(seq)
    req_id = request_id or src_request_id or ""
    receipt: dict[str, Any] = {
        "seq": seq,
        "receipt_no": rid,
        "回执编号": rid,
        "receipt_id": rid,
        "kind": kind,
        "类型": kind,
        "module": module,
        "模块": module,
        "entity_id": entity_id,
        "ref_no": ref_no or "",
        "原号": ref_no or "",
        "业务原号": ref_no or "",
        "action": action or "",
        "动作": action or "",
        "request_id": req_id,
        "请求号": req_id,
        "source": source_dict,
        "请求来源": source_dict.get("请求来源") or source_dict.get("channel") or "",
        "terminal": src_terminal,
        "终端编号": src_terminal,
        "operator": source_dict.get("operator") or source_dict.get("值班员") or "",
        "role": source_dict.get("role") or source_dict.get("班次角色") or "",
        "offline": src_offline,
        "scope": scope,
        "sync_state": sync_state,
        "ok": bool(ok),
        "success": bool(ok),
        "accepted": bool(ok),
        "message": message,
        "回执消息": message,
        "result_status": result_status or "",
        "status": result_status or ("已受理" if ok else "不予受理"),
        "effective": effective,
        "有效处置": effective if effective is not None else None,
        "created_at": now_iso(),
        "occurred_at": occurred_at or now_iso(),
    }
    if extra:
        for key, value in extra.items():
            receipt.setdefault(key, value)
            receipt[key] = value
    rows.append(receipt)
    _save_list(RECEIPTS_KEY, rows)
    return receipt


def local_receipt(
    *,
    kind: str,
    message: str,
    terminal: str,
    ref_no: str,
    action: str = "",
    request_id: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成终端离线侧的本地回执（不进中央台账，复网补报后才生成中央回执）。"""
    stamp = datetime.now().strftime("%H%M%S")
    rid = f"LOCAL-RCV-{terminal or 'TERM'}-{stamp}-{len(request_id) or 0}"
    receipt = {
        "receipt_no": rid,
        "回执编号": rid,
        "kind": kind,
        "module": "handover",
        "ref_no": ref_no,
        "原号": ref_no,
        "action": action,
        "request_id": request_id,
        "terminal": terminal,
        "ok": True,
        "message": message,
        "scope": "terminal_local",
        "sync_state": "pending",
        "offline": True,
        "created_at": now_iso(),
    }
    if extra:
        receipt.update(extra)
    return receipt


# ---------------------------------------------------------------------------
# 业务原号解析与有效撤回处置
# ---------------------------------------------------------------------------

def business_ref(entry: dict[str, Any], primary_field: str = "") -> str:
    """取一条工作台记录的业务原号（优先模块首字段，如通告编号/浮标编号）。"""
    if primary_field and entry.get(primary_field):
        return str(entry[primary_field])
    for key in ("通告编号", "浮标编号", "航标编号", "登记编号", "board_no", "原号"):
        if entry.get(key):
            return str(entry[key])
    return str(entry.get("id", ""))


def find_effective_withdrawal(notice_no: str) -> dict[str, Any] | None:
    """回查 H12 的两个撤回请求，返回其中“有效撤回处置”的那条回执。

    有效 = 受理通过（ok）且被标记 effective；同一通告的重复撤回在受理闸门
    处即被拒，不会成为有效处置。
    """
    for row in _load_list(RECEIPTS_KEY):
        if row.get("module") != "notice":
            continue
        if row.get("action") != "撤回记录":
            continue
        if str(row.get("ref_no", "")) != str(notice_no):
            continue
        if row.get("ok") and row.get("effective") is True:
            return row
    # 兜底：回执未标 effective 时，以“成功且结果状态为已撤回”的最早一条为准。
    candidate = None
    for row in _load_list(RECEIPTS_KEY):
        if (row.get("module") == "notice" and row.get("action") == "撤回记录"
                and str(row.get("ref_no", "")) == str(notice_no)
                and row.get("ok") and row.get("result_status") == "已撤回"):
            candidate = candidate or row
    return candidate


def list_withdrawal_requests(notice_no: str) -> list[dict[str, Any]]:
    """按各自结果回查某条通告的全部撤回请求（含被拒的重复请求）。"""
    return list_receipts(module="notice", action="撤回记录", ref_no=notice_no)
