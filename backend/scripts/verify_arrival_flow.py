"""到场签到/隔离带开工 端到端验证脚本。

对运行中的后端执行需求场景：
1. 东坡 09 时 8 人回执落库后模拟响应打断，重放取回原凭条；
2. 班长用预计 12 人的原工段提交开工报到，取得在办号；
3. 同一班组补报 09 时实际 6 人，原 8 人报告保留为已补正；
4. 重新打开工段核对在办号、确认人数与凭条链；
5. 用第一次在办号签开工，采用时段回填调度席；
6. 校验已采用时段不可改写、未确认到场不能签开工、退回补证与重新报到。

用法：python3 verify_arrival_flow.py [base_url]   （默认 http://127.0.0.1:8010）
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8010"

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  —— {detail}" if detail else ""))


def call(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode())


def create(module: str, values: dict) -> dict:
    return call("POST", f"/api/{module}", {"values": values})


def action(module: str, entry_id: int, act: str, remark: str | None = None) -> dict:
    payload: dict = {"action": act}
    if remark is not None:
        payload["remark"] = remark
    return call("POST", f"/api/{module}/{entry_id}/actions", payload)


def get(module: str, entry_id: int) -> dict:
    return call("GET", f"/api/{module}/{entry_id}")


def query(module: str, **params: str) -> dict:
    qs = "&".join(f"{urllib.request.quote(k)}={urllib.request.quote(v)}" for k, v in params.items())
    return call("GET", f"/api/{module}?{qs}")


def main() -> int:
    # ---- 准备：东坡火情的调度指令（预计 12 人）与隔离带工段 ----
    dispatch = create("dispatch_order", {
        "关联火情": "FR-001（松岭东坡火情）",
        "调度队伍": "PATR-0003 松岭巡护队",
        "调度人数": "12人",
        "携带装备": "风力灭火机3台、水泵1套",
        "出发时间": "2026-09-03 08:40",
        "指挥长": "孙救火",
        "备注说明": "东坡增援调度",
    })
    did = dispatch["entry"]["id"]
    check("创建东坡调度指令（预计12人）", dispatch["ok"] and did > 0, f"调度id={did}")

    section = create("fireline_build", {
        "关联火情": "FR-001（松岭东坡火情）",
        "开设位置": "松岭东坡西侧山脊线",
        "隔离带宽度": "30米",
        "开设长度": "800米",
        "作业队伍": "PATR-0003 松岭巡护队",
        "现场指挥": "孙救火",
        "关联调度": str(did),
        "备注说明": "东坡隔离带工段",
    })
    fid = section["entry"]["id"]
    check("创建隔离带工段", section["ok"] and fid > 0, f"工段id={fid}")

    # ---- 09 时 8 人回执落库，响应被打断后重放 ----
    receipt_req = {
        "关联调度": str(did),
        "班组": "PATR-0003 松岭巡护队",
        "到场时段": "2026-09-03 09:00",
        "到场人数": "8",
        "签到人": "孙救火",
        "请求标识": "REQ-DP-0900-A",
        "备注说明": "东坡 09 时到场签到",
    }
    first = create("arrival_receipt", receipt_req)
    receipt_no = first["entry"]["凭条编号"]
    check("提交 09 时 8 人回执落库", first["ok"] and first["entry"]["status"] == "已登记", receipt_no)

    replay = create("arrival_receipt", receipt_req)
    same_no = replay["entry"]["凭条编号"] == receipt_no
    listed = query("arrival_receipt", **{"班组": "PATR-0003", "到场时段": "2026-09-03 09:00"})
    check("重放取回原凭条且未重复登记", replay["ok"] and same_no and listed["total"] == 1,
          f"凭条={replay['entry']['凭条编号']}，该时段共{listed['total']}条")

    # ---- 班长用预计 12 人的原工段提交开工报到 ----
    report = action("fireline_build", fid, "开工报到")
    zb = report["entry"]["在办号"]
    check("开工报到取得在办号", report["ok"] and report["entry"]["status"] == "报到待签" and bool(zb), zb)
    check("报到预计人数来自调度指令", report["entry"]["报到预计人数"] == "12人",
          report["entry"]["报到预计人数"])

    # ---- 同一班组补报 09 时实际 6 人 ----
    correction = create("arrival_receipt", {
        **receipt_req,
        "到场人数": "6",
        "请求标识": "REQ-DP-0900-B",
        "更正凭条": receipt_no,
        "备注说明": "补报更正：实际 6 人",
    })
    new_no = correction["entry"]["凭条编号"]
    original = get("arrival_receipt", first["entry"]["id"])
    check("补报生成新凭条", correction["ok"] and new_no != receipt_no, new_no)
    check("原 8 人报告保留为已补正", original["status"] == "已补正" and original["到场人数"] == "8人",
          f"{original['凭条编号']}={original['status']}")

    # ---- 重新打开原工段核对 ----
    reopened = get("fireline_build", fid)
    ac = reopened["arrival_check"]
    check("重新打开工段核对确认人数为 6", ac["确认人数"] == 6, f"确认人数={ac['确认人数']}")
    check("工段在办号仍是第一次的", ac["在办号"] == zb, ac["在办号"])
    check("凭条链完整可查（8人已补正+6人已登记）",
          len(ac["凭条列表"]) == 2
          and ac["凭条列表"][0]["状态"] == "已补正"
          and ac["凭条列表"][1]["状态"] == "已登记",
          "、".join(f"{r['凭条编号']}:{r['状态']}" for r in ac["凭条列表"]))

    # ---- 用第一次在办号签开工 ----
    sign = action("fireline_build", fid, "签开工")
    check("签开工按凭条核定实际人数 6 人",
          sign["ok"] and sign["entry"]["实际开工人数"] == "6人" and sign["entry"]["status"] == "开设中",
          sign["entry"].get("实际开工人数", sign["message"]))
    check("采用到场时段记录为 09:00", sign["entry"]["采用到场时段"] == "2026-09-03 09:00",
          sign["entry"]["采用到场时段"])

    after = get("fireline_build", fid)["arrival_check"]
    check("已确认用工时点=09:00", after["已确认用工时点"] == ["2026-09-03 09:00"],
          str(after["已确认用工时点"]))

    # ---- 回填调度席巡查 ----
    dsp = get("dispatch_order", did)
    backfill = dsp.get("开工回填", "")
    check("调度席回填已采用时段与班组",
          "PATR-0003 松岭巡护队" in backfill and "2026-09-03 09:00" in backfill and "6人" in backfill,
          backfill)

    # ---- 不同时段分别可查 ----
    by_slot = query("arrival_receipt", **{"班组": "PATR-0003", "到场时段": "2026-09-03 09:00"})
    check("按班组+时段分别查到真实人数", by_slot["total"] == 2,
          "、".join(f"{r['凭条编号']}:{r['到场人数']}({r['status']})" for r in by_slot["items"]))

    # ---- 已采用时段不可被补报改写 ----
    rewrite = create("arrival_receipt", {
        **receipt_req, "到场人数": "5", "请求标识": "REQ-DP-0900-C", "更正凭条": new_no,
    })
    check("已采用时段补报被拒绝", not rewrite["ok"] and "已用于开工审批" in rewrite["message"],
          rewrite["message"])
    rewrite_old = create("arrival_receipt", {
        **receipt_req, "到场人数": "5", "请求标识": "REQ-DP-0900-D", "更正凭条": receipt_no,
    })
    check("已补正原凭条补报同样被拒绝", not rewrite_old["ok"] and "已用于开工审批" in rewrite_old["message"],
          rewrite_old["message"])

    # ---- 重复签开工被拒绝，人数不累计 ----
    again = action("fireline_build", fid, "签开工")
    check("重复签开工被拒绝", not again["ok"], again["message"])

    # ---- 未确认到场的班组不能凭预计人数签开工 ----
    section2 = create("fireline_build", {
        "关联火情": "FR-001（松岭东坡火情）",
        "开设位置": "松岭东坡北侧沟谷",
        "隔离带宽度": "20米",
        "作业队伍": "PATR-0009 东坡村志愿队",
        "关联调度": str(did),
    })
    fid2 = section2["entry"]["id"]
    action("fireline_build", fid2, "开工报到")
    denied = action("fireline_build", fid2, "签开工")
    check("无到场凭条不能仅凭预计人数签开工", not denied["ok"] and "尚无确认到场凭条" in denied["message"],
          denied["message"])

    # ---- 退回补证与重新报到 ----
    ret = action("fireline_build", fid2, "退回补证", remark="东坡村志愿队班长")
    st = get("fireline_build", fid2)
    check("退回补证后责任与可继续状态分别可查",
          ret["ok"] and st["arrival_check"]["补证责任"] == "东坡村志愿队班长"
          and st["arrival_check"]["可以继续"] is False,
          f"责任={st['arrival_check']['补证责任']}")
    zb2 = st["arrival_check"]["在办号"]
    re_report = action("fireline_build", fid2, "开工报到")
    check("补证后凭原在办号重新报到",
          re_report["ok"] and re_report["entry"]["在办号"] == zb2 and re_report["entry"]["status"] == "报到待签",
          re_report["entry"]["在办号"])

    failed = [name for name, ok, _ in CHECKS if not ok]
    print(f"\n共 {len(CHECKS)} 项检查，通过 {len(CHECKS) - len(failed)} 项")
    if failed:
        print("未通过：" + "、".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
