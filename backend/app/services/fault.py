"""故障上报领域服务：确认故障后检查关联巡检报告，触发部件消耗警告。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class FaultService(BaseModuleService):
    MODULE = "fault"
    ENTITY = "故障上报"
    OPERATION_TERM = "确认故障"
    LIST_FIELDS = ["故障时间", "故障现象", "影响范围", "紧急程度", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["故障时间", "故障现象", "影响范围"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认故障": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def related_inspections(self) -> list[dict[str, Any]]:
        """查找有异常的已确认巡检报告。"""
        return [r for r in store.rows("inspection")
                if int(r.get("异常项数", 0)) > 0 and r.get("status") == "已确认"]

    def low_spare_warning(self) -> list[str]:
        """查找部件现有量低于安全储备量的项。"""
        spare_rows = store.rows("sparepart")
        warnings = []
        for s in spare_rows:
            if s.get("status") == "已确认":
                qty = int(s.get("现有数量", 0))
                safety = int(s.get("安全存量", 0))
                if qty < safety:
                    warnings.append(s.get("备件名称", "未知"))
        return warnings

    def apply_action_side_effects(self, entry, action: str, target: str) -> None:
        """确认故障后核对备件存量，不足时在附注里给出部件消耗警告。"""
        if target != "已确认":
            return
        low = self.low_spare_warning()
        if low:
            entry["附注"] = f"{entry.get('附注','')} [部件不足: {','.join(low)}]"
            entry["abnormal"] = True
