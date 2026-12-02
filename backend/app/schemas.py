"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    # 统一回执适配：登记/动作可带回最新回执号与回执对象；旧调用方忽略即可。
    receipt_no: str | None = None
    receipt: dict[str, Any] | None = None


class _SourceAware(BaseModel):
    """请求来源的通用字段；未声明的来源别名也保留在 model_extra 中。"""

    model_config = ConfigDict(extra="allow")

    source: dict[str, Any] | str | None = None
    terminal: str | None = None
    terminal_id: str | None = None
    source_terminal: str | None = None
    operator: str | None = None
    role: str | None = None
    request_id: str | None = None
    idempotency_key: str | None = None
    offline: bool | None = None
    remark: str | None = None


class EntryPayload(_SourceAware):
    values: dict[str, Any] = Field(default_factory=dict)


class ActionPayload(_SourceAware):
    action: str
