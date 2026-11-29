"""入库放行端到端测试：正式合格结论是唯一收货条件。

覆盖业务场景：
- 首检不合格批次在月台等正式复检，入库窗口保留但不能确认；
- 另一张持合格报告的入库单先占最后一个库位，并引用正确的报告；
- 合格复检签出后首批才能入库，且引用复检报告而非首检；
- 重提入库幂等，不重复占库位；同一库位/批次不允许第二张已生效入库单；
- 入库回执能追回放行时的实际依据，即使报告事后变化。
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.main import app
from app.routers.warehouse import get_release_receipt
from app.services import service_for
from app.services.quality_rules import (
    REINSPECTION,
    is_qualified_conclusion,
    qualified_release_report,
)
from app.store import store
from tests.helpers import (
    create_confirmed_filling,
    create_qc_report,
    create_warehouse_order,
)

wh_svc = service_for("warehouse_honey")
qc_svc = service_for("quality_lab")


def setup_two_batches():
    """构造两批灌装：A 首检不合格，B 首检合格。"""
    fill_a = create_confirmed_filling()
    fill_b = create_confirmed_filling()

    first_fail = create_qc_report(fill_a["id"], "菌落总数超标，判定不合格")
    assert first_fail["检测轮次"] == "首检"

    first_pass = create_qc_report(fill_b["id"], "全部指标合格，准予入库")
    assert first_pass["检测轮次"] == "首检"
    return fill_a, fill_b, first_fail, first_pass


class TestFormalQualifiedVerdictIsRequired:
    def test_unqualified_confirmed_report_cannot_release(self):
        """已确认但判定不合格的报告不能放行——修复前的误收漏洞。"""
        fill_a, _fill_b, first_fail, _ = setup_two_batches()

        # 报告本身在质检工作台是「已确认」状态
        assert first_fail["status"] == "已确认"
        assert not is_qualified_conclusion(first_fail["判定结论"])
        assert qualified_release_report(fill_a["id"]) is None

        # 入库单可以登记（保留窗口等复检），但当批入库判定必须是不准予入库
        order_a = create_warehouse_order(fill_a["id"], "月台暂存区-DOCK-01")
        assert "暂不准予入库" in order_a["当批入库判定"]
        assert order_a["实际是否入库"] == "否"

        # 尝试确认入库必须被拒绝
        result, msg = wh_svc.run_action(order_a["id"], "登记入库")
        assert result is None
        assert "无正式合格判定" in msg
        # 入库单仍是待处理状态，窗口保留，仓员可继续跟进
        assert store.find("warehouse_honey", order_a["id"])["status"] == "草稿"

    def test_pending_report_cannot_release(self):
        """待确认报告（草稿/待确认状态）同样不能作为放行依据。"""
        fill = create_confirmed_filling()
        report, missing = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "17%",
            "判定结论": "合格", "关联灌装批次": fill["id"],
        })
        assert report is not None, missing
        report, _ = qc_svc.run_action(report["id"], "提交确认")
        assert report["status"] == "待确认"

        order = create_warehouse_order(fill["id"], "测试区-PENDING")
        result, msg = wh_svc.run_action(order["id"], "登记入库")
        assert result is None
        assert "待确认报告不能作为放行依据" in msg

    def test_blank_conclusion_cannot_release(self):
        """已确认但未写合格结论的报告也不能放行。"""
        assert not is_qualified_conclusion("")
        assert not is_qualified_conclusion("待复检")

    def test_withdrawn_latest_report_does_not_block_qualified_one(self):
        """最新报告被撤回后，仍有效的合格首检可以放行（撤回报告不作为依据）。"""
        fill = create_confirmed_filling()
        first = create_qc_report(fill["id"], "全部指标合格")
        # 登记复检并撤回：撤回的报告既不能放行也不能盖过合格首检
        recheck, _ = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "22%",
            "判定结论": "复检不合格", "关联灌装批次": fill["id"],
        })
        qc_svc.run_action(recheck["id"], "签发报告")
        qc_svc.run_action(recheck["id"], "撤回记录")
        assert store.find("quality_lab", recheck["id"])["status"] == "已撤回"

        report = qualified_release_report(fill["id"])
        assert report is not None and report["id"] == first["id"]

        order = create_warehouse_order(fill["id"], "J-08-撤回场景")
        confirmed, msg = wh_svc.run_action(order["id"], "登记入库")
        assert confirmed is not None, msg
        assert int(confirmed["关联放行报告"]) == first["id"]


class TestTwoOrdersOneSlotScenario:
    def test_qualified_order_takes_last_slot_and_references_correct_report(self):
        """合格批次先安排进最后一个库位，实际引用它自己的合格报告。"""
        fill_a, fill_b, _first_fail, first_pass = setup_two_batches()
        last_slot = "C-09-末位库位"

        # A 的入库单在月台窗口等待复检
        order_a = create_warehouse_order(fill_a["id"], last_slot)
        blocked, block_msg = wh_svc.run_action(order_a["id"], "登记入库")
        assert blocked is None

        # B 持合格报告申请同一个最后空位，应能成功入库
        order_b = create_warehouse_order(fill_b["id"], last_slot)
        confirmed_b, msg = wh_svc.run_action(order_b["id"], "登记入库")
        assert confirmed_b is not None, msg
        assert confirmed_b["实际是否入库"] == "是"
        # 实际放行依据是 B 自己的首检合格报告
        assert int(confirmed_b["关联放行报告"]) == first_pass["id"]
        assert f"报告ID:{first_pass['id']}" in confirmed_b["放行依据快照"]
        assert "首检" in confirmed_b["放行依据快照"]

        # 库位已被 B 占用，A 即使复检合格后再提同库位也不能重复占用
        recheck = create_qc_report(fill_a["id"], "复检全部指标合格")
        assert recheck["检测轮次"] == REINSPECTION
        # 换库位后 A 才能入库，且引用的是复检报告而不是不合格首检
        order_a2 = create_warehouse_order(fill_a["id"], "C-10-复检专区")
        confirmed_a, msg = wh_svc.run_action(order_a2["id"], "登记入库")
        assert confirmed_a is not None, msg
        assert int(confirmed_a["关联放行报告"]) == recheck["id"]
        assert "复检" in confirmed_a["放行依据快照"]
        assert str(recheck["id"]) in confirmed_a["放行依据快照"]

        # A 的原始未办成入库单仍保留，仓员可跟进其状态
        original = store.find("warehouse_honey", order_a["id"])
        assert original is not None and original["实际是否入库"] == "否"

    def test_slot_cannot_be_occupied_twice(self):
        """同一库位两张已生效入库单：第二张必须被拦截。"""
        _fill_a, fill_b, _f, first_pass = setup_two_batches()
        slot = "D-01-唯一库位"
        order_b = create_warehouse_order(fill_b["id"], slot)
        confirmed, msg = wh_svc.run_action(order_b["id"], "登记入库")
        assert confirmed is not None, msg

        another_fill = create_confirmed_filling()
        create_qc_report(another_fill["id"], "全部合格")
        competing = create_warehouse_order(another_fill["id"], slot)
        result, msg = wh_svc.run_action(competing["id"], "登记入库")
        assert result is None
        assert "已被入库单" in msg and "占用" in msg
        # 未办成的单子保持原状，不占库位
        assert store.find("warehouse_honey", competing["id"])["status"] == "草稿"


class TestReportIdentityAndReceipt:
    def test_first_and_recheck_keep_separate_identities(self):
        """首检与复检是两张独立报告，复检不能在没有首检时登记。"""
        fill = create_confirmed_filling()
        fresh = create_confirmed_filling()

        first = create_qc_report(fill["id"], "不合格")
        recheck = create_qc_report(fill["id"], "复检合格")
        assert first["id"] != recheck["id"]
        assert first["检测轮次"] == "首检"
        assert recheck["检测轮次"] == "复检"
        # 两张报告都仍在，互不覆盖
        rows = [r for r in store.find_by_field("quality_lab", "关联灌装批次", str(fill["id"]))
                if r["status"] != "已撤回"]
        assert {r["id"] for r in rows} == {first["id"], recheck["id"]}

        # 没有首检的批次直接登记复检要被拒绝
        report, missing = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "17%",
            "判定结论": "合格", "关联灌装批次": fresh["id"],
            "检测轮次": REINSPECTION,
        })
        assert report is None
        assert "尚无首检报告" in missing[0]

        # 已有首检后再显式登记第二张首检也要被拒绝，必须走复检
        dup_first, missing = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "17%",
            "判定结论": "合格", "关联灌装批次": fill["id"],
            "检测轮次": "首检",
        })
        assert dup_first is None
        assert "再次检测必须登记为复检" in missing[0]

        # 不带轮次登记时自动判为复检
        auto_round, missing = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "17%",
            "判定结论": "合格", "关联灌装批次": fill["id"],
        })
        assert auto_round is not None, missing
        assert auto_round["检测轮次"] == REINSPECTION

    def test_receipt_recovers_actual_basis_after_report_changes(self):
        """报告事后变化，入库回执仍能追回放行时引用的实际报告与结论。"""
        fill = create_confirmed_filling()
        first = create_qc_report(fill["id"], "全部指标合格")
        order = create_warehouse_order(fill["id"], "E-02-回执库位")
        confirmed, msg = wh_svc.run_action(order["id"], "登记入库")
        assert confirmed is not None, msg

        receipt = wh_svc.release_receipt(order["id"])
        assert receipt is not None
        assert int(receipt["关联放行报告ID"]) == first["id"]
        assert receipt["实际是否入库"] == "是"
        assert f"报告ID:{first['id']}" in receipt["放行依据快照"]

        # 事后该批次又出现一张新的不合格复检报告：已入库事实不变，
        # 回执仍指向放行当时的合格首检
        new_report, _ = qc_svc.create_entry({
            "检测项目": "水分", "标准限值": "20%", "实测数值": "22%",
            "判定结论": "复检不合格", "关联灌装批次": fill["id"],
        })
        qc_svc.run_action(new_report["id"], "签发报告")
        receipt_after = wh_svc.release_receipt(order["id"])
        assert int(receipt_after["关联放行报告ID"]) == first["id"]
        assert store.find("warehouse_honey", order["id"])["实际是否入库"] == "是"

    def test_receipt_endpoint_registered_before_dynamic_route(self):
        """回执路由可直接调用，且在应用中排在通用动态路由之前。"""
        fill = create_confirmed_filling()
        report = create_qc_report(fill["id"], "全部指标合格")
        order = create_warehouse_order(fill["id"], "F-03-HTTP库位")
        wh_svc.run_action(order["id"], "登记入库")

        # 直接调用路由函数，等价于 GET /api/warehouse_honey/{id}/receipt
        data = get_release_receipt(order["id"])
        assert data["关联放行报告ID"] == report["id"]
        assert data["放行报告当前内容"]["id"] == report["id"]

        with pytest.raises(HTTPException) as exc:
            get_release_receipt(999999)
        assert exc.value.status_code == 404

        # 固定回执路径必须注册在通用动态资源路由之上
        paths = list(app.openapi()["paths"].keys())
        assert "/api/warehouse_honey/{entry_id}/receipt" in paths
        assert "/api/{module}/{entry_id}/actions" in paths
        assert paths.index("/api/warehouse_honey/{entry_id}/receipt") < paths.index(
            "/api/{module}/{entry_id}/actions"
        )


class TestIdempotencyAndSingleEffect:
    def test_same_order_confirm_takes_effect_once(self):
        """同一批次同一张入库单的办理结果只能生效一次，重提不多占库位。"""
        fill = create_confirmed_filling()
        create_qc_report(fill["id"], "全部指标合格")
        slot = "G-04-幂等库位"
        order = create_warehouse_order(fill["id"], slot)

        first, msg = wh_svc.run_action(order["id"], "登记入库")
        assert first is not None and first["实际是否入库"] == "是"
        effective_after_first = wh_svc._effective_warehouse_rows()
        assert any(row["id"] == order["id"] for row in effective_after_first)

        # 再次提交同一入库单：幂等回执，不新增记录、不重复占库位
        again, msg = wh_svc.run_action(order["id"], "登记入库")
        assert again is not None
        assert "无需重复办理" in msg
        effective_after_second = wh_svc._effective_warehouse_rows()
        same_slot = [r for r in effective_after_second if r.get("存放区域") == slot]
        assert len(same_slot) == 1 and same_slot[0]["id"] == order["id"]

    def test_one_batch_cannot_have_two_effective_orders(self):
        """同一灌装批次第二张入库单即使换库位也不能再确认入库。"""
        fill = create_confirmed_filling()
        create_qc_report(fill["id"], "全部指标合格")
        order1 = create_warehouse_order(fill["id"], "H-05-批次库位A")
        confirmed, msg = wh_svc.run_action(order1["id"], "登记入库")
        assert confirmed is not None, msg

        order2 = create_warehouse_order(fill["id"], "H-06-批次库位B")
        result, msg = wh_svc.run_action(order2["id"], "登记入库")
        assert result is None
        assert "只能生效一次" in msg
        assert store.find("warehouse_honey", order2["id"])["实际是否入库"] == "否"

    def test_unconfirmed_order_does_not_hold_slot(self):
        """未办成（草稿/待确认/撤回）的入库单不占库位，后来者可正常申请。"""
        fill_a, fill_b, _f, _p = setup_two_batches()
        slot = "I-07-竞用库位"
        waiting = create_warehouse_order(fill_a["id"], slot)
        # A 无合格报告，确认失败，单子保持草稿
        result, _ = wh_svc.run_action(waiting["id"], "登记入库")
        assert result is None

        # B 申请同库位应成功
        order_b = create_warehouse_order(fill_b["id"], slot)
        confirmed, msg = wh_svc.run_action(order_b["id"], "登记入库")
        assert confirmed is not None, msg
        assert confirmed["存放区域"] == slot
