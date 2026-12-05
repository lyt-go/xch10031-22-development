"""到场签到领域服务：保存现场到场凭条，支持幂等重放与补报更正。

- 同一请求标识重放时取回原凭条，不重复登记，避免开工人数累计两次。
- 补报更正生成新凭条并把原凭条标记为已补正，原报告保留可回查。
- 已用于开工审批（已采用）的时段不允许再被补报改写。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 生效中的凭条状态：已登记（最新有效）、已采用（已用于开工审批）。
EFFECTIVE_STATUSES = ("已登记", "已采用")


def parse_headcount(value: Any) -> int | None:
    """把「8」「8人」一类写法解析成正整数人数，解析不出返回 None。"""
    match = re.match(r"\s*(\d+)", str(value or ""))
    if not match:
        return None
    count = int(match.group(1))
    return count if count > 0 else None


class ArrivalReceiptService(BaseModuleService):
    MODULE = "arrival_receipt"
    ENTITY = "到场凭条"
    OPERATION_TERM = "到场签到"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联调度", "班组", "到场时段", "到场人数", "签到人", "请求标识", "更正凭条", "凭条编号", "备注说明"]
    REQUIRED_FIELDS = ["关联调度", "班组", "到场时段", "到场人数", "请求标识"]
    STATUS_ORDER = ["已登记", "已补正", "已采用"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str], str]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, [f"缺少必填字段：{'、'.join(missing)}"], ""
        rows = store.rows(self.MODULE)
        request_key = str(values.get("请求标识")).strip()
        # 幂等重放：同一请求标识直接取回原凭条，不重复登记。
        for row in rows:
            if str(row.get("请求标识", "")).strip() == request_key:
                return row, [], f"重放到场请求，取回原凭条{row.get('凭条编号')}（未重复登记）"
        count = parse_headcount(values.get("到场人数"))
        if count is None:
            return None, ["到场人数需为正整数"], ""
        dispatch_id = str(values.get("关联调度")).strip()
        team = str(values.get("班组")).strip()
        slot = str(values.get("到场时段")).strip()
        corrects = str(values.get("更正凭条") or "").strip()
        if corrects:
            return self._create_correction(rows, values, count, dispatch_id, team, slot, corrects)
        # 新签到：同一调度、同一班组、同一时段只允许一条生效凭条，其余须走补报。
        for row in rows:
            if (
                row.get("status") in EFFECTIVE_STATUSES
                and str(row.get("关联调度", "")).strip() == dispatch_id
                and str(row.get("班组", "")).strip() == team
                and str(row.get("到场时段", "")).strip() == slot
            ):
                return None, [
                    f"{team}在{slot}已有生效凭条{row.get('凭条编号')}，"
                    f"如需调整人数请提交补报并在更正凭条中填写{row.get('凭条编号')}"
                ], ""
        entry = self._new_receipt(rows, values, count, dispatch_id, team, slot, "")
        return entry, [], f"到场凭条{entry['凭条编号']}已登记（{slot} {count}人）"

    def _create_correction(
        self,
        rows: list[dict[str, Any]],
        values: dict[str, Any],
        count: int,
        dispatch_id: str,
        team: str,
        slot: str,
        corrects: str,
    ) -> tuple[dict[str, Any] | None, list[str], str]:
        original = next(
            (row for row in rows if str(row.get("凭条编号", "")) == corrects), None
        )
        if original is None and corrects.isdigit():
            original = next((row for row in rows if row.get("id") == int(corrects)), None)
        if original is None:
            return None, [f"更正凭条{corrects}不存在，无法补报"], ""
        if (
            str(original.get("关联调度", "")).strip() != dispatch_id
            or str(original.get("班组", "")).strip() != team
            or str(original.get("到场时段", "")).strip() != slot
        ):
            return None, [f"补报须与原凭条{original.get('凭条编号')}保持同一关联调度、班组和到场时段"], ""
        status = original.get("status")
        if status == "已采用":
            return None, [f"凭条{original.get('凭条编号')}的时段已用于开工审批，不能改写"], ""
        if status == "已补正":
            # 同一调度、班组、时段最多一条生效凭条，直接定位它作为补报对象。
            latest = next(
                (
                    row for row in rows
                    if str(row.get("关联调度", "")).strip() == dispatch_id
                    and str(row.get("班组", "")).strip() == team
                    and str(row.get("到场时段", "")).strip() == slot
                    and row.get("status") in EFFECTIVE_STATUSES
                ),
                None,
            )
            if latest is None:
                return None, [f"凭条{original.get('凭条编号')}已被补正"], ""
            if latest.get("status") == "已采用":
                return None, [f"凭条{original.get('凭条编号')}已被补正，且该时段已用于开工审批，不能改写"], ""
            return None, [f"凭条{original.get('凭条编号')}已被补正，请对最新生效凭条{latest.get('凭条编号')}补报"], ""
        # 原报告保留为已补正，更正内容登记为新凭条。
        original["status"] = "已补正"
        original["pending"] = False
        entry = self._new_receipt(rows, values, count, dispatch_id, team, slot, str(original.get("凭条编号", "")))
        return entry, [], f"补报已登记为{entry['凭条编号']}，原凭条{original.get('凭条编号')}保留为已补正"

    def _new_receipt(
        self,
        rows: list[dict[str, Any]],
        values: dict[str, Any],
        count: int,
        dispatch_id: str,
        team: str,
        slot: str,
        corrects: str,
    ) -> dict[str, Any]:
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry["凭条编号"] = f"ARR-{entry['id']:04d}"
        entry["关联调度"] = dispatch_id
        entry["班组"] = team
        entry["到场时段"] = slot
        entry["到场人数"] = f"{count}人"
        entry["签到人"] = str(values.get("签到人") or "").strip()
        entry["请求标识"] = str(values.get("请求标识")).strip()
        entry["更正凭条"] = corrects
        entry["备注说明"] = str(values.get("备注说明") or "").strip()
        entry["status"] = "已登记"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry
