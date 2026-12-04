"""队列管理领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.services.redelivery import append_log, writeback_deadletter
from app.store import store


class QueueService(BaseModuleService):
    MODULE = "queue"
    ENTITY = "队列"
    OPERATION_TERM = "队列确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["队列名称", "最大长度", "当前积压", "消费速率", "负责人", "附注"]
    REQUIRED_FIELDS = ["队列名称", "最大长度", "当前积压"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"队列确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        note = (remark or "").strip()
        if action == "队列确认" and note:
            # 凭重投核对单受理：备注里带核对单号时走死信重投受理流程。
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            checklist, message = self._accept_redelivery(entry, self._checklist_no(note))
            if checklist is None:
                return None, message
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            self.after_action(entry, action)
            return entry, message
        return super()._run_action(entry_id, action, remark)

    @staticmethod
    def _checklist_no(note: str) -> str:
        match = re.search(r"CHK-[\w-]+", note)
        return match.group(0) if match else note

    def _accept_redelivery(
        self, entry: dict[str, Any], checklist_no: str
    ) -> tuple[dict[str, Any] | None, str]:
        checklist = next(
            (row for row in store.rows("redelivery") if row.get("核对单号") == checklist_no),
            None,
        )
        if checklist is None:
            return None, f"重投核对单 {checklist_no} 不存在"
        queue_name = str(entry.get("队列名称") or "").strip()
        holder = str(checklist.get("承接队列") or "")
        lease_state = str(checklist.get("租约状态") or "未签发")
        if holder and lease_state == "执行器已领取":
            return None, f"该轮死信已由{holder}实际领取，{queue_name}不得触发第二次领取"
        if checklist.get("status") in ("已领取", "已关闭"):
            return None, f"重投核对单 {checklist_no} 已结束，不能再次受理"
        candidates = [
            name.strip()
            for name in str(checklist.get("候选队列") or "").split("、")
            if name.strip()
        ]
        if queue_name not in candidates:
            return None, f"队列{queue_name}不在核对单 {checklist_no} 的候选队列中"
        try:
            backlog = int(str(entry.get("当前积压", "")).strip())
            capacity = int(str(entry.get("最大长度", "")).strip())
        except (TypeError, ValueError):
            append_log(checklist, f"{queue_name} 拒收：接收条件（积压/最大长度）无法核实")
            return None, f"队列{queue_name}拒收：接收条件无法核实，死信保留原办理资格"
        if backlog >= capacity:
            # 队列拒收只留办理记录，死信保留原来的办理资格。
            append_log(checklist, f"{queue_name} 拒收：当前积压 {backlog}/{capacity} 已满")
            return None, f"队列{queue_name}拒收：当前积压 {backlog} 已达最大长度 {capacity}，死信保留原办理资格"
        if holder and lease_state == "已签发待领取":
            if holder == queue_name:
                return None, f"{queue_name}已受理核对单 {checklist_no}，接手租约等待执行器领取"
            unclaimed = checklist.get("核实结果") == "未领用"
            voucher = str(checklist.get("回绝凭据") or "")
            if not unclaimed and not voucher:
                return None, (
                    f"{holder}已持有接手租约，需执行端核实未领用或凭原回绝凭据后，"
                    f"{queue_name}才能受理"
                )
            # 确认原承接方从未开始：撤销其租约，本轮改投当前队列。
            reason = "执行端核实未领用" if unclaimed else f"回绝凭据 {voucher}"
            append_log(checklist, f"{holder} 撤销（{reason}）；{queue_name} 受理，接手租约已发出")
            checklist["承接队列"] = queue_name
            checklist["租约状态"] = "已签发待领取"
            checklist["核实结果"] = ""
            checklist["回绝凭据"] = ""
            writeback_deadletter(checklist, f"{queue_name} 已受理重投（{holder} 已撤销：{reason}）", bump_count=True)
            return checklist, f"{queue_name}已受理核对单 {checklist_no}（{holder} 已撤销：{reason}）"
        checklist["承接队列"] = queue_name
        checklist["租约状态"] = "已签发待领取"
        checklist["status"] = "已受理"
        checklist["pending"] = True
        append_log(checklist, f"{queue_name} 受理，接手租约已发出")
        writeback_deadletter(checklist, f"{queue_name} 已受理重投", bump_count=True)
        return checklist, f"{queue_name}已受理核对单 {checklist_no}，接手租约已发出"
