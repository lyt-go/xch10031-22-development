"""扑救调度领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

「开工回填」由隔离带开设签开工时写入，供调度席巡查已采用的到场时段、班组和人数。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class DispatchOrderService(BaseModuleService):
    MODULE = "dispatch_order"
    ENTITY = "调度指令"
    OPERATION_TERM = "下达指令"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联火情", "调度队伍", "调度人数", "携带装备", "出发时间", "到达时间", "指挥长", "备注说明", "开工回填"]
    REQUIRED_FIELDS = ["关联火情", "调度队伍", "调度人数"]
    STATUS_ORDER = ["待调度", "已调度", "出发途中", "已到达", "已撤回"]
    ACTION_RULES = {"下达指令": "已调度", "确认出发": "出发途中", "确认到达": "已到达", "撤回队伍": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回队伍"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str], str]:
        entry, problems, message = super()._create_entry(values)
        if entry is not None:
            entry["开工回填"] = ""
        return entry, problems, message
