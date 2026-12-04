# 重投核对单验收测试：去向对照、唯一转投资格、改投与回写死信清单。
import threading

from app.services import SERVICES
from app.store import store


def _find(module, field, value):
    return next((row for row in store.rows(module) if row.get(field) == value), None)


def _new_deadletter(dead_no, origin="队列A", reason="执行超时，重试次数耗尽"):
    svc = SERVICES["deadletter"]
    entry, missing = svc.create_entry({
        "死信编号": dead_no, "原始队列": origin, "失败原因": reason,
        "重投次数": "0", "负责人": "测试值班", "附注": "",
    })
    assert entry is not None, missing
    return entry


def _ensure_checklist(dead_no):
    opened = next(
        (row for row in store.rows("redelivery")
         if row.get("死信编号") == dead_no and row.get("status") in ("待受理", "已受理")),
        None,
    )
    if opened is not None:
        return opened
    dead = _find("deadletter", "死信编号", dead_no)
    entry, message = SERVICES["deadletter"].run_action(dead["id"], "发起重投")
    assert entry is not None, message
    return _find("redelivery", "死信编号", dead_no)


def _accept(queue_name, checklist_no):
    queue = _find("queue", "队列名称", queue_name)
    return SERVICES["queue"].run_action(queue["id"], "队列确认", remark=checklist_no)


class TestRedelivery:
    def test_destination_view_snapshot(self):
        # 按 D91 打开去向对照：核对单展示原队列 A、本轮失败原因、候选队列及各自接收条件
        checklist = _ensure_checklist("D91")
        dead = _find("deadletter", "死信编号", "D91")
        assert checklist["核对单号"] == "CHK-D91-1"
        assert checklist["原队列"] == "队列A"
        assert checklist["失败原因"] == dead["失败原因"]
        assert "队列A" in checklist["候选队列"]
        assert "队列B" in checklist["候选队列"]
        assert "队列A" in checklist["接收条件"]
        assert "队列B" in checklist["接收条件"]
        assert checklist["租约状态"] == "未签发"
        # 同一死信已有进行中的核对单时不能重复发起
        again, message = SERVICES["deadletter"].run_action(dead["id"], "发起重投")
        assert again is None
        assert "CHK-D91-1" in message

    def test_concurrent_accept_single_eligibility(self):
        # 同时从 A 和 B 的队列确认入口办同一死信，只建立一份有效的转投资格
        _new_deadletter("D-C1")
        checklist = _ensure_checklist("D-C1")
        barrier = threading.Barrier(2)
        results = {}

        def accept(name):
            barrier.wait()
            results[name] = _accept(name, checklist["核对单号"])

        threads = [threading.Thread(target=accept, args=(name,)) for name in ("队列A", "队列B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        winners = [name for name, (entry, _) in results.items() if entry is not None]
        assert len(winners) == 1
        loser = next(name for name in results if name not in winners)
        assert results[loser][1]  # 失败方拿到可读原因
        current = _find("redelivery", "核对单号", checklist["核对单号"])
        assert current["承接队列"] == winners[0]
        assert current["租约状态"] == "已签发待领取"
        # 接收结果回写死信清单
        dead = _find("deadletter", "死信编号", "D-C1")
        assert dead["重投次数"] == "1"
        assert checklist["核对单号"] in dead["附注"]
        assert winners[0] in dead["附注"]

    def test_claimed_blocks_second_claim(self):
        # A 实际开始（执行器真正领到）后断线，从 B 登记不得触发第二次领取
        _new_deadletter("D-C2")
        checklist = _ensure_checklist("D-C2")
        entry, message = _accept("队列A", checklist["核对单号"])
        assert entry is not None, message
        # 一次接收后区分：接手租约已发出 ≠ 执行器真正领到
        current = _find("redelivery", "核对单号", checklist["核对单号"])
        assert current["租约状态"] == "已签发待领取"
        claimed, message = SERVICES["redelivery"].run_action(current["id"], "登记执行领取")
        assert claimed is not None, message
        assert claimed["租约状态"] == "执行器已领取"
        assert claimed["status"] == "已领取"
        entry, message = _accept("队列B", checklist["核对单号"])
        assert entry is None
        assert "不得触发第二次领取" in message
        # 独立的 D92 可以登记
        d92 = _ensure_checklist("D92")
        entry, message = _accept("队列B", d92["核对单号"])
        assert entry is not None, message
        dead92 = _find("deadletter", "死信编号", "D92")
        assert dead92["重投次数"] == "1"

    def test_refusal_voucher_redirect(self):
        # D93 已由 A 签出但执行器回绝领取，拿到原回绝凭据后 B 处理同一重投轮
        checklist = _ensure_checklist("D93")
        entry, message = _accept("队列A", checklist["核对单号"])
        assert entry is not None, message
        # 没有凭据时 B 不能受理
        entry, message = _accept("队列B", checklist["核对单号"])
        assert entry is None
        assert "回绝凭据" in message or "核实" in message
        refused, message = SERVICES["redelivery"].run_action(
            checklist["id"], "登记执行回绝", remark="RJ-D93-01")
        assert refused is not None, message
        assert refused["回绝凭据"] == "RJ-D93-01"
        entry, message = _accept("队列B", checklist["核对单号"])
        assert entry is not None, message
        # 查看原核对单可读到 A 的撤销及 B 的实际受理
        current = _find("redelivery", "核对单号", checklist["核对单号"])
        assert current["承接队列"] == "队列B"
        assert "队列A 撤销" in current["办理记录"]
        assert "队列B 受理" in current["办理记录"]
        assert "RJ-D93-01" in current["办理记录"]

    def test_unclaimed_verification_redirect(self):
        # A 拿到凭条但领取答复迟到，执行端核实未领用后值班员改投 B
        _new_deadletter("D-C3")
        checklist = _ensure_checklist("D-C3")
        entry, message = _accept("队列A", checklist["核对单号"])
        assert entry is not None, message
        # B 空出席位，但 A 的租约未核实放弃前 B 不能受理
        entry, message = _accept("队列B", checklist["核对单号"])
        assert entry is None
        assert "核实" in message
        verified, message = SERVICES["redelivery"].run_action(
            checklist["id"], "执行端核实未领", remark="执行端回执：从未开始")
        assert verified is not None, message
        assert verified["核实结果"] == "未领用"
        entry, message = _accept("队列B", checklist["核对单号"])
        assert entry is not None, message
        current = _find("redelivery", "核对单号", checklist["核对单号"])
        assert current["承接队列"] == "队列B"
        assert "队列A 撤销（执行端核实未领用）" in current["办理记录"]
        assert "队列B 受理" in current["办理记录"]

    def test_rejection_keeps_eligibility(self):
        # 队列拒收后死信仍保留原来的办理资格
        _new_deadletter("D-C4")
        full, missing = SERVICES["queue"].create_entry({
            "队列名称": "队列FULL", "最大长度": "5", "当前积压": "5",
            "消费速率": "0/分", "负责人": "测试值班", "附注": "",
        })
        assert full is not None, missing
        checklist = _ensure_checklist("D-C4")
        entry, message = SERVICES["queue"].run_action(
            full["id"], "队列确认", remark=checklist["核对单号"])
        assert entry is None
        assert "拒收" in message
        dead = _find("deadletter", "死信编号", "D-C4")
        assert dead["重投次数"] == "0"
        current = _find("redelivery", "核对单号", checklist["核对单号"])
        assert current["status"] == "待受理"
        assert not current["承接队列"]
        # 其他候选队列仍可正常受理
        entry, message = _accept("队列A", checklist["核对单号"])
        assert entry is not None, message


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])
