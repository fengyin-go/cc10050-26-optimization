"""变价补算接口：按规格与时间窗冻结快照、跨页勾选、提交批次，并读取告警回执。

路径刻意都在三段以上（``/api/change_history/backfill/...``），避免和通用资源路由
``/api/{module}/{entry_id}`` 抢占匹配。业务判断全部落在领域服务里。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import backfill as backfill_store
from app.services import service_for

router = APIRouter(prefix="/api/change_history/backfill", tags=["变价补算"])


def _history():
    service = service_for("change_history")
    if service is None:  # pragma: no cover - 模块注册表写死在本仓库里
        raise HTTPException(status_code=500, detail="变价历史流水服务未注册")
    return service


def _alert():
    service = service_for("price_alert")
    if service is None:  # pragma: no cover
        raise HTTPException(status_code=500, detail="变价告警规则服务未注册")
    return service


class SelectionPayload(BaseModel):
    filters: dict[str, Any] = Field(default_factory=dict)
    size: int = 20
    resume: bool = True


class ChoosePayload(BaseModel):
    ids: list[int] = Field(default_factory=list)
    selected: bool = True


class SubmitPayload(BaseModel):
    ids: list[int] | None = None


class RevisePayload(BaseModel):
    old_price: float
    new_price: float
    occurred_at: str | None = None


class DeliverPayload(BaseModel):
    entry_id: int


@router.post("/selections")
def create_selection(payload: SelectionPayload) -> dict[str, Any]:
    """按商品规格 + 发现时间窗冻结一轮补算快照。"""
    return _history().create_selection(
        payload.filters, page_size=payload.size, resume=payload.resume)


@router.get("/selections")
def list_selections(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """最近使用过的筛选凭据，供运营返回时恢复上次条件。"""
    service = _history()
    selections = service.list_selections(limit=limit)
    return {
        "items": selections,
        "total": len(selections),
        "page": 1,
        "size": limit,
        "resume": selections[0] if selections else None,
    }


@router.get("/selections/{selection_no}/page")
def selection_page(
    selection_no: str,
    page: int = Query(default=1, ge=1),
    size: int | None = Query(default=None, ge=1, le=200),
) -> dict[str, Any]:
    """在冻结快照上翻页，迟到记录单独列出，不挤动当前页。"""
    return _history().selection_page(selection_no, page=page, size=size)


@router.post("/selections/{selection_no}/choose")
def choose(selection_no: str, payload: ChoosePayload) -> dict[str, Any]:
    """跨页勾选待补算记录，返回每条被拒绝的原因。"""
    return _history().choose(selection_no, payload.ids, selected=payload.selected)


@router.post("/selections/{selection_no}/submit")
def submit(selection_no: str, payload: SubmitPayload) -> dict[str, Any]:
    """提交本轮选择，消费为补算批次；同轮重复提交只返回原批次。"""
    return _history().submit_selection(selection_no, payload.ids)


@router.get("/batches/{batch_no}")
def batch_detail(batch_no: str) -> dict[str, Any]:
    """查看批次明细：实际补算、此前已处理与回执。"""
    batch = _history().batch_detail(batch_no)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"补算批次 {batch_no} 不存在")
    return batch


@router.get("/batches/{batch_no}/receipts")
def batch_receipts(batch_no: str) -> dict[str, Any]:
    """查看批次下所有告警规则写回的回执。"""
    batch = backfill_store.BATCHES.get(batch_no)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"补算批次 {batch_no} 不存在")
    return {
        "batch_no": batch_no,
        "selection_no": batch["selection_no"],
        "filters": batch["filters"],
        "signature": batch["signature"],
        "alert": batch.get("alert"),
        "receipts": batch["receipts"],
        "total": len(batch["receipts"]),
    }


@router.post("/deliver")
def deliver(payload: DeliverPayload) -> dict[str, Any]:
    """迟到变价送达，进入下一轮补算范围。"""
    return _history().deliver_change(payload.entry_id)


@router.post("/entries/{entry_id}/revise")
def revise(entry_id: int, payload: RevisePayload) -> dict[str, Any]:
    """实际修订一笔变价，修订号 +1 后作为新事件进入下一轮。"""
    return _history().revise_change(
        entry_id, payload.old_price, payload.new_price, payload.occurred_at)


@router.get("/timeline")
def timeline(limit: int = Query(default=50, ge=1, le=500)) -> dict[str, Any]:
    """补算与处置流水，用于核对翻页期间谁处理了哪一条。"""
    items = backfill_store.TIMELINE[-limit:]
    return {"items": items, "total": len(backfill_store.TIMELINE)}


alert_router = APIRouter(prefix="/api/price_alert", tags=["变价补算"])


@alert_router.post("/{entry_id}/backfill/batches/{batch_no}/consume")
def consume_batch(entry_id: int, batch_no: str) -> dict[str, Any]:
    """告警规则读取指定补算批次，逐笔判定并写回实际补算与已处理凭据。"""
    return _alert().consume_backfill_batch(entry_id, batch_no)


@alert_router.get("/{entry_id}/backfill/batches/{batch_no}/receipts")
def alert_receipts(entry_id: int, batch_no: str) -> dict[str, Any]:
    """查看某条规则在指定批次下写回的回执。"""
    return _alert().batch_receipt(entry_id, batch_no)
