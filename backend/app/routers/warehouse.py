"""成品仓储专属接口：入库回执追溯。

放在通用资源路由之前注册，避免被 /api/{module} 动态路由抢先匹配。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.services import service_for

router = APIRouter(prefix="/api/warehouse_honey", tags=["成品仓储"])


@router.get("/{entry_id}/receipt")
def get_release_receipt(entry_id: int) -> dict:
    """追回某张入库单放行时实际引用的检测报告与当时的合格结论。"""
    service = service_for("warehouse_honey")
    receipt = service.release_receipt(entry_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"仓储记录 {entry_id} 不存在或已归档")
    return receipt
