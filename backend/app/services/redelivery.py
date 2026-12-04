"""重投核对单领域服务：跟踪死信重投轮的候选队列、接手租约签发与执行器领取。

一份核对单对应一份死信的一轮重投：
- 待受理：已生成核对单，还没有队列受理；
- 已受理：某个候选队列已在队列确认入口凭单受理，接手租约已发出、等待执行器领取；
- 已领取：执行器真正领到，本轮重投完成；
- 已关闭：核对单被关闭，死信可另起新一轮。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService, timestamp
from app.store import store

OPEN_STATUSES = ("待受理", "已受理")


def append_log(checklist: dict[str, Any], text: str) -> None:
    """在办理记录上追加一行带时间戳的日志，供核对单追溯。"""
    log = str(checklist.get("办理记录") or "")
    line = f"{timestamp()} {text}"
    checklist["办理记录"] = f"{log}\n{line}" if log else line


def writeback_deadletter(checklist: dict[str, Any], text: str, *, bump_count: bool = False) -> None:
    """把接收/领取结果回写死信清单：附注追加核对单轨迹，受理时累加重投次数。"""
    for row in store.rows("deadletter"):
        if row.get("死信编号") != checklist.get("死信编号"):
            continue
        if bump_count:
            try:
                count = int(str(row.get("重投次数") or "0").strip())
            except ValueError:
                count = 0
            row["重投次数"] = str(count + 1)
        note = str(row.get("附注") or "")
        piece = f"[{checklist.get('核对单号')}] {text}"
        row["附注"] = f"{note}；{piece}" if note else piece
        row["pending"] = True
        break


class RedeliveryService(BaseModuleService):
    MODULE = "redelivery"
    ENTITY = "重投核对单"
    OPERATION_TERM = "受理确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["核对单号", "死信编号", "原队列", "失败原因", "候选队列", "接收条件",
                   "承接队列", "租约状态", "办理记录", "负责人", "附注"]
    REQUIRED_FIELDS = ["核对单号", "死信编号", "原队列", "失败原因", "候选队列"]
    STATUS_ORDER = ["待受理", "已受理", "已领取", "已关闭"]
    ACTION_RULES = {"关闭核对单": "已关闭"}
    NEGATIVE_ACTIONS = ["关闭核对单"]

    def _run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "登记执行领取":
            return self._register_claim(entry)
        if action == "执行端核实未领":
            return self._register_unclaimed(entry, remark)
        if action == "登记执行回绝":
            return self._register_refusal(entry, remark)
        return super()._run_action(entry_id, action, remark)

    @staticmethod
    def _register_claim(entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """执行器真正领到：接手租约从「已签发待领取」推进到「执行器已领取」。"""
        if entry.get("租约状态") != "已签发待领取":
            return None, "当前没有等待执行器领取的接手租约"
        holder = str(entry.get("承接队列") or "未指定队列")
        entry["租约状态"] = "执行器已领取"
        entry["status"] = "已领取"
        entry["pending"] = False
        entry["abnormal"] = False
        append_log(entry, f"{holder} 执行器已实际领取，本轮重投完成")
        writeback_deadletter(entry, f"{holder} 执行器已实际领取，本轮重投完成")
        return entry, f"核对单 {entry['核对单号']} 执行器已实际领取"

    @staticmethod
    def _register_unclaimed(
        entry: dict[str, Any], remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        """执行端核实未领用：为值班员改投其他候选队列提供凭据。"""
        if entry.get("租约状态") != "已签发待领取":
            return None, "仅接手租约等待执行器领取时才能登记执行端核实"
        entry["核实结果"] = "未领用"
        note = f"（{remark.strip()}）" if remark and remark.strip() else ""
        append_log(entry, f"执行端核实未领用{note}，可改投其他候选队列")
        return entry, "已登记执行端核实未领用，其他候选队列可凭此受理"

    @staticmethod
    def _register_refusal(
        entry: dict[str, Any], remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        """执行器回绝领取：登记原回绝凭据，其他候选队列凭此受理同一重投轮。"""
        if entry.get("租约状态") != "已签发待领取":
            return None, "仅接手租约等待执行器领取时才能登记执行回绝"
        voucher = (remark or "").strip() or f"RJ-{entry['核对单号']}"
        entry["回绝凭据"] = voucher
        append_log(entry, f"执行器回绝领取，回绝凭据：{voucher}")
        return entry, f"已登记执行器回绝领取（凭据 {voucher}），其他候选队列可凭此受理"
