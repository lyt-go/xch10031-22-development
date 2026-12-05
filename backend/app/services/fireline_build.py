"""隔离带开设领域服务：开工以现场到场凭条审批实际人数，并回填调度席巡查。

- 开工报到受理后发给在办号，未签开工前可退回补证，补证后凭原在办号继续。
- 签开工必须依据到场签到模块的生效凭条核定实际开工人数，
  没有确认到场的班组不能只凭调度预计人数当作已在场开工。
- 签开工采用对应时段的凭条（标记为已采用，防止补报改写），
  并把已采用时段和班组回填给扑救调度供调度席巡查。
"""
from __future__ import annotations

from typing import Any

from app.services.arrival_receipt import EFFECTIVE_STATUSES, parse_headcount
from app.services.base import BaseModuleService
from app.store import store

# 系统维护字段：登记时不接受用户填写，由流程动作写入。
SYSTEM_FIELDS = ["在办号", "报到预计人数", "实际开工人数", "采用到场时段", "补证责任"]

NEXT_STEP = {
    "待开设": "提交开工报到",
    "报到待签": "核对到场凭条后签开工，或退回补证",
    "待补证": "补证后凭原在办号重新开工报到",
    "开设中": "施工登记或完成开设",
    "已开设": "完成开设",
    "需加宽": "加宽作业",
}


class FirelineBuildService(BaseModuleService):
    MODULE = "fireline_build"
    ENTITY = "开设记录"
    OPERATION_TERM = "开工报到"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "关联火情", "开设位置", "隔离带宽度", "开设长度", "作业队伍", "完成时间", "现场指挥", "备注说明",
        "关联调度", "在办号", "报到预计人数", "实际开工人数", "采用到场时段", "补证责任",
    ]
    REQUIRED_FIELDS = ["关联火情", "开设位置", "隔离带宽度"]
    STATUS_ORDER = ["待开设", "报到待签", "待补证", "开设中", "已开设", "需加宽"]
    ACTION_RULES = {
        "开工报到": "报到待签",
        "签开工": "开设中",
        "退回补证": "待补证",
        "施工登记": "已开设",
        "完成开设": "需加宽",
        "加宽作业": "待开设",
    }
    NEGATIVE_ACTIONS = ["退回补证"]
    CO_EDIT_MODULES = ["arrival_receipt", "dispatch_order"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str], str]:
        entry, problems, message = super()._create_entry(values)
        if entry is not None:
            for field in SYSTEM_FIELDS:
                entry[field] = ""
        return entry, problems, message

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        result = dict(entry)
        result["arrival_check"] = self._arrival_check(entry)
        return result

    def _run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "开工报到":
            return self._report_start(entry)
        if action == "退回补证":
            return self._return_for_supplement(entry, remark)
        if action == "签开工":
            return self._sign_start(entry)
        return super()._run_action(entry_id, action, remark=remark)

    # ---- 流程动作 ----

    def _report_start(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        status = entry.get("status")
        if status == "报到待签":
            return entry, f"开工报到已受理，在办号{entry.get('在办号')}继续有效"
        if status not in ("待开设", "待补证"):
            return None, f"当前状态「{status}」不能提交开工报到"
        if not entry.get("在办号"):
            entry["在办号"] = f"ZB-FB-{entry['id']:04d}"
        dispatch, _ = self._section_receipts(entry)
        entry["报到预计人数"] = str(dispatch.get("调度人数", "")) if dispatch else ""
        entry["补证责任"] = ""
        entry["status"] = "报到待签"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"开工报到已受理，在办号{entry['在办号']}，签开工前以到场凭条核实实际人数"

    def _return_for_supplement(self, entry: dict[str, Any], remark: str | None) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "报到待签":
            return None, f"当前状态「{entry.get('status')}」不能退回补证"
        duty = str(remark or "").strip() or f"{entry.get('作业队伍') or '作业班组'}班长"
        entry["补证责任"] = duty
        entry["status"] = "待补证"
        entry["pending"] = True
        entry["abnormal"] = True
        return entry, f"已退回补证，补证责任：{duty}；补证后凭在办号{entry.get('在办号')}重新报到"

    def _sign_start(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "报到待签":
            return None, f"当前状态「{entry.get('status')}」不能签开工"
        team = str(entry.get("作业队伍") or "").strip()
        dispatch, receipts = self._section_receipts(entry)
        if dispatch is None:
            return None, "未找到关联调度指令，无法核对到场凭条"
        effective = [row for row in receipts if row.get("status") in EFFECTIVE_STATUSES]
        if not effective:
            estimate = entry.get("报到预计人数") or "人数"
            return None, f"{team or '作业班组'}尚无确认到场凭条，不能仅凭调度预计{estimate}签开工"
        total = sum(parse_headcount(row.get("到场人数")) or 0 for row in effective)
        slots = sorted({str(row.get("到场时段", "")).strip() for row in effective})
        zb = str(entry.get("在办号", ""))
        for row in effective:
            if row.get("status") == "已登记":
                row["status"] = "已采用"
                row["pending"] = False
                row["_adopted_by"] = entry["id"]
                row["_adopted_zb"] = zb
        entry["实际开工人数"] = f"{total}人"
        entry["采用到场时段"] = "、".join(slots)
        entry["补证责任"] = ""
        entry["status"] = "开设中"
        entry["pending"] = True
        entry["abnormal"] = False
        receipt_nos = [str(row.get("凭条编号", "")) for row in effective]
        # 回填调度席巡查：已采用的时段、班组、人数与凭条。
        info = {
            "工段": entry["id"],
            "在办号": zb,
            "班组": team,
            "时段": slots,
            "开工人数": total,
            "凭条": receipt_nos,
        }
        dispatch.setdefault("_arrival_backfill", []).append(info)
        summary = (
            f"工段#{entry['id']}（{zb}）{team} "
            f"{'、'.join(slots)}→{total}人（凭条{'、'.join(receipt_nos)}）"
        )
        existing = str(dispatch.get("开工回填") or "").strip()
        dispatch["开工回填"] = f"{existing}；{summary}" if existing else summary
        return entry, f"已签开工：实际开工{total}人，采用时段{'、'.join(slots)}，已回填调度席巡查"

    # ---- 到场凭条核对 ----

    def _resolve_dispatch(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        raw = str(entry.get("关联调度") or "").strip()
        if raw.isdigit():
            row = store.find("dispatch_order", int(raw))
            if row is not None:
                return row
        refs = (entry.get("_cross_refs") or {}).get("dispatch_order") or []
        if refs:
            row = store.find("dispatch_order", int(refs[0]))
            if row is not None:
                return row
        team = str(entry.get("作业队伍") or "").strip()
        fire = str(entry.get("关联火情") or "").strip()
        for row in store.rows("dispatch_order"):
            if team and str(row.get("调度队伍", "")).strip() != team:
                continue
            if fire and str(row.get("关联火情", "")).strip() != fire:
                continue
            return row
        return None

    def _section_receipts(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        dispatch = self._resolve_dispatch(entry)
        if dispatch is None:
            return None, []
        team = str(entry.get("作业队伍") or "").strip()
        receipts = []
        for row in store.rows("arrival_receipt"):
            if str(row.get("关联调度", "")).strip() != str(dispatch["id"]):
                continue
            if team and str(row.get("班组", "")).strip() != team:
                continue
            receipts.append(row)
        return dispatch, receipts

    def _arrival_check(self, entry: dict[str, Any]) -> dict[str, Any]:
        dispatch, receipts = self._section_receipts(entry)
        effective = [row for row in receipts if row.get("status") in EFFECTIVE_STATUSES]
        confirmed = sum(parse_headcount(row.get("到场人数")) or 0 for row in effective)
        status = str(entry.get("status", ""))
        estimate = str(entry.get("报到预计人数") or "").strip()
        if not estimate and dispatch is not None:
            estimate = str(dispatch.get("调度人数", ""))
        return {
            "在办号": entry.get("在办号") or "",
            "关联调度": dispatch.get("id") if dispatch else "",
            "报到预计人数": estimate,
            "确认人数": confirmed,
            "补证责任": entry.get("补证责任") or "",
            "可以继续": status != "待补证",
            "下一步": NEXT_STEP.get(status, ""),
            "已确认用工时点": [s for s in str(entry.get("采用到场时段") or "").split("、") if s],
            "凭条列表": [
                {
                    "凭条编号": row.get("凭条编号"),
                    "到场时段": row.get("到场时段"),
                    "到场人数": row.get("到场人数"),
                    "状态": row.get("status"),
                    "更正凭条": row.get("更正凭条") or "",
                }
                for row in sorted(receipts, key=lambda item: item.get("id", 0))
            ],
        }
