"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

补算路由必须在通用资源路由（``/api/{module}``）之前注册，
否则 ``/api/change_history/backfill/...`` 会被 ``/api/{module}/{entry_id}`` 抢先匹配。
"""
from __future__ import annotations

from app.routers import backfill, resource

ROUTERS = [backfill, resource]
