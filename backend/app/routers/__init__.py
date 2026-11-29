"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, warehouse

# warehouse 含固定路径 /api/warehouse_honey/{id}/receipt，
# 必须排在通用动态路由 resource 之前，否则会被 /api/{module} 抢先匹配。
ROUTERS = [warehouse, resource]
