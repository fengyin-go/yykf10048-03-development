"""死信队列领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService, timestamp
from app.services.redelivery import OPEN_STATUSES
from app.store import store


class DeadletterService(BaseModuleService):
    MODULE = "deadletter"
    ENTITY = "死信"
    OPERATION_TERM = "死信确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["死信编号", "原始队列", "失败原因", "重投次数", "负责人", "附注"]
    REQUIRED_FIELDS = ["死信编号", "原始队列", "失败原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"死信确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "发起重投":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            return self._start_redelivery(entry)
        return super()._run_action(entry_id, action, remark)

    def _start_redelivery(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """生成重投核对单：快照死信编号、原队列与当时的失败原因，列出候选队列及接收条件。"""
        dead_no = str(entry.get("死信编号") or "").strip()
        if not dead_no:
            return None, "缺少死信编号，无法发起重投"
        rounds = [row for row in store.rows("redelivery") if row.get("死信编号") == dead_no]
        opened = next((row for row in rounds if row.get("status") in OPEN_STATUSES), None)
        if opened is not None:
            return None, f"死信 {dead_no} 已有进行中的重投核对单 {opened['核对单号']}"
        origin = str(entry.get("原始队列") or "").strip()
        candidates: list[str] = []
        conditions: dict[str, str] = {}

        def add_candidate(name: str, condition: str) -> None:
            if name and name not in conditions:
                candidates.append(name)
                conditions[name] = condition

        queue_rows = store.rows("queue")
        origin_row = next((row for row in queue_rows if row.get("队列名称") == origin), None)
        if origin_row is not None:
            add_candidate(origin, f"原队列，{self._condition_text(origin_row)}")
        elif origin:
            add_candidate(origin, "原队列（未在队列管理登记，接收条件待核实）")
        for row in queue_rows:
            try:
                int(str(row.get("当前积压", "")).strip())
                int(str(row.get("最大长度", "")).strip())
            except (TypeError, ValueError):
                continue
            add_candidate(str(row.get("队列名称") or "").strip(), self._condition_text(row))
        if not candidates:
            return None, "没有可对照的候选队列，无法发起重投"
        rows = store.rows("redelivery")
        checklist_no = f"CHK-{dead_no}-{len(rounds) + 1}"
        reason = str(entry.get("失败原因") or "")
        checklist = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "核对单号": checklist_no,
            "死信编号": dead_no,
            "原队列": origin,
            "失败原因": reason,
            "候选队列": "、".join(candidates),
            "接收条件": "；".join(f"{name}：{conditions[name]}" for name in candidates),
            "承接队列": "",
            "租约状态": "未签发",
            "办理记录": f"{timestamp()} 自死信 {dead_no} 发起第 {len(rounds) + 1} 轮重投，失败原因：{reason}",
            "负责人": entry.get("负责人", ""),
            "附注": "",
            "条件明细": conditions,
            "核实结果": "",
            "回绝凭据": "",
            "status": "待受理",
            "pending": True,
            "abnormal": False,
        }
        rows.append(checklist)
        note = str(entry.get("附注") or "")
        piece = f"[{checklist_no}] 已发起第 {len(rounds) + 1} 轮重投"
        entry["附注"] = f"{note}；{piece}" if note else piece
        return entry, f"已生成重投核对单 {checklist_no}，候选队列：{'、'.join(candidates)}"

    @staticmethod
    def _condition_text(row: dict[str, Any]) -> str:
        return f"当前积压低于最大长度（{row.get('当前积压', '?')}/{row.get('最大长度', '?')}）"
