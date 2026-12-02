"""业务路由汇总：通用资源路由 + 共用工作台工作流路由。

工作流路由（回执回查、H12 撤回、B13 交接复测）必须先于通用资源路由注册，
这样 ``/api/receipts``、``/api/handover/...`` 等固定路径不会被
``/api/{module}`` 动态路由抢先匹配。
"""
from app.routers import workflow, resource

ROUTERS = [workflow, resource]
