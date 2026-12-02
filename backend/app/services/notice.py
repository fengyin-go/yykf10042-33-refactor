"""航行通告领域服务：字段、状态和动作来自业务配置，受理/回执走共用规则。

H12 一类通告可能存在两个撤回请求：第一个受理为“有效撤回处置”，
重复撤回在统一受理闸门处被拒并各自留下回执，可按回执号/通告编号回查。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class NoticeService(BaseModuleService):
    MODULE = "notice"
    ENTITY = "航行通告"
    OPERATION_TERM = "确认通告"
    #: 启用同一通告重复撤回受理闸门（两个撤回请求按各自结果回查）。
    WITHDRAWAL_DEDUP = True
    LIST_FIELDS = ["通告编号", "发布单位", "发布时间", "有效期限", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["通告编号", "发布单位", "发布时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认通告": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
