"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。

登记与动作的受理检查、请求来源解析和回执写法统一收敛到
:mod:`app.services.workbench_common`；各模块仍只声明字段、状态和动作规则，
响应契约保持 ``{ok, message, entry}`` 不变。
"""
from __future__ import annotations

from typing import Any

from app.store import store
from app.services import workbench_common as wb


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
    ACTION_HOLD = None
    #: 是否启用“同一业务原号的重复撤回不予重复受理”闸门（航行通告启用）。
    WITHDRAWAL_DEDUP: bool = False

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return store.find(self.MODULE, entry_id)

    def create_entry(
        self, values: dict[str, Any], context: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
        with store.edit(self.MODULE):
            return self._create_entry(values, context)

    def _create_entry(
        self, values: dict[str, Any], context: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
        source = wb.parse_source(context)
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            message = f"缺少必填字段：{'、'.join(missing)}"
            receipt = wb.record_receipt(
                kind="register", module=self.MODULE, ok=False, message=message,
                source=source, action="登记", extra={"missing": missing},
            )
            return None, missing, receipt
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        ref = wb.business_ref(entry, self.LIST_FIELDS[0] if self.LIST_FIELDS else "")
        receipt = wb.record_receipt(
            kind="register", module=self.MODULE, entity_id=entry["id"], ref_no=ref,
            action="登记", ok=True, message=f"{self.ENTITY}已登记", source=source,
            result_status=entry["status"],
        )
        return entry, [], receipt

    def run_action(
        self, entry_id: int, action: str, context: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        """执行动作，返回 ``(entry, message, receipt)``。

        旧调用方只解包前两个值也兼容（receipt 为第三个返回值）。
        """
        with store.edit(self.MODULE):
            return self._run_action(entry_id, action, context)

    def accept_action(
        self, entry: dict[str, Any], action: str, source: wb.RequestSource
    ) -> tuple[bool, str | None, dict[str, Any]]:
        """统一受理闸门钩子；默认只做各模块自有的重复撤回检查。

        返回 ``(rejected, message, meta)``。业务差异在子类或本方法的共享规则里扩展。
        """
        if self.WITHDRAWAL_DEDUP and action == "撤回记录":
            ref = wb.business_ref(entry, self.LIST_FIELDS[0] if self.LIST_FIELDS else "")
            prior = wb.find_effective_withdrawal(ref)
            if prior is not None or entry.get("status") == "已撤回":
                prior_no = prior.get("receipt_no") if prior else ""
                message = (
                    f"{self.ENTITY} {ref} 已有有效撤回处置"
                    f"（回执 {prior_no}），本次撤回请求不予重复受理，"
                    "两个撤回请求请按各自回执结果回查"
                )
                return True, message, {
                    "gate": "withdrawal_dedup",
                    "prior_receipt_no": prior_no,
                    "effective": False,
                }
            return False, None, {"gate": "withdrawal_dedup", "effective": True}
        return False, None, {}

    def _run_action(
        self, entry_id: int, action: str, context: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        source = wb.parse_source(context)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            message = f"{self.ENTITY} {entry_id} 不存在或已归档"
            receipt = wb.record_receipt(
                kind="action", module=self.MODULE, entity_id=entry_id, action=action,
                ok=False, message=message, source=source,
            )
            return None, message, receipt
        ref = wb.business_ref(entry, self.LIST_FIELDS[0] if self.LIST_FIELDS else "")
        target = self.ACTION_RULES.get(action)
        if target is None:
            message = f"动作「{action}」不属于{self.MODULE}可执行范围"
            receipt = wb.record_receipt(
                kind="action", module=self.MODULE, entity_id=entry_id, ref_no=ref,
                action=action, ok=False, message=message, source=source,
            )
            return None, message, receipt

        rejected, gate_message, gate_meta = self.accept_action(entry, action, source)
        if rejected and gate_message:
            receipt = wb.record_receipt(
                kind="withdrawal" if action == "撤回记录" else "action",
                module=self.MODULE, entity_id=entry_id, ref_no=ref, action=action,
                ok=False, message=gate_message, source=source,
                effective=gate_meta.get("effective", False), extra=gate_meta,
            )
            return None, gate_message, receipt

        hold = self.ACTION_HOLD
        if hold and action == hold['action']:
            field = hold['match_field']
            if not entry.get(field):
                message = f"缺少{field}，无法核验"
                receipt = wb.record_receipt(
                    kind="action", module=self.MODULE, entity_id=entry_id, ref_no=ref,
                    action=action, ok=False, message=message, source=source,
                )
                return None, message, receipt
            if any(row.get(field) == entry[field] and row['status'] == hold['source_status']
                   for row in store.rows(hold['source'])):
                message = hold['message']
                receipt = wb.record_receipt(
                    kind="action", module=self.MODULE, entity_id=entry_id, ref_no=ref,
                    action=action, ok=False, message=message, source=source,
                )
                return None, message, receipt
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        # 模块自定义副作用（备件扣减、关联统计、异常标记等），在统一状态落定后执行。
        self.apply_action_side_effects(entry, action, target)
        message = f"{self.ENTITY}已{action}"
        is_withdrawal = action == "撤回记录"
        receipt = wb.record_receipt(
            kind="withdrawal" if is_withdrawal else "action",
            module=self.MODULE, entity_id=entry_id, ref_no=ref, action=action,
            ok=True, message=message, source=source, result_status=target,
            effective=bool(gate_meta.get("effective", True)) if is_withdrawal else None,
            extra={"gate": gate_meta.get("gate")} if gate_meta else None,
        )
        return entry, message, receipt

    def apply_action_side_effects(
        self, entry: dict[str, Any], action: str, target: str
    ) -> None:
        """动作状态落定后的模块专属副作用；默认无。"""
        return None

    def domain_snapshot(self) -> dict[str, Any]:
        """返回本模块的状态统计与业务对象，供其他模块读取。"""
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录",
            "count": len(rows),
            "by_status": by_status,
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }
