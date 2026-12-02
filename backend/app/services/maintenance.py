"""维修记录领域服务：确认维修消耗备件后更新备件现有数量，关联故障上报。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class MaintenanceService(BaseModuleService):
    MODULE = "maintenance"
    ENTITY = "维修记录"
    OPERATION_TERM = "确认维修"
    LIST_FIELDS = ["维修日期", "维修内容", "更换部件", "维修人员", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["维修日期", "维修内容", "更换部件"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认维修": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def consume_spare(self, part_name: str) -> bool:
        """维修更换部件后扣减备件存量。"""
        spare_rows = store.rows("sparepart")
        for s in spare_rows:
            if s.get("备件名称") == part_name and s.get("status") == "已确认":
                qty = int(s.get("现有数量", 0))
                if qty > 0:
                    s["现有数量"] = str(qty - 1)
                    return True
        return False

    def apply_action_side_effects(self, entry, action: str, target: str) -> None:
        """确认维修时扣减更换部件的备件存量，扣减失败标记异常。"""
        if target != "已确认":
            return
        part = str(entry.get("更换部件", ""))
        if part:
            consumed = self.consume_spare(part)
            if not consumed:
                entry["abnormal"] = True
