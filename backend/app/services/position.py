"""浮标定位领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

B13 复测关联 H12 的有效撤回处置后，从指定接班台的实际签收记录办理正式送检；
定位记录本身仍走原按钮（提交确认等）与原工作台状态，字段和响应不变。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PositionService(BaseModuleService):
    MODULE = "position"
    ENTITY = "浮标定位"
    OPERATION_TERM = "确认定位"
    ACTION_HOLD = None
    LIST_FIELDS = ["浮标编号", "当前经度", "当前纬度", "定位时间", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["浮标编号", "当前经度", "当前纬度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认定位": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
