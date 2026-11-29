"""测试辅助：构造一条可签发质检报告的完整灌装业务链（灌装已确认 + 标签已确认）。"""
from __future__ import annotations

from app.services import service_for


def create_confirmed_filling() -> dict:
    """基于已确认的调配批次 1，依次创建并确认灌装、标签，返回灌装批次记录。"""
    fill_svc = service_for("filling_line")
    fill, missing = fill_svc.create_entry({
        "瓶型规格": "500g测试瓶", "灌装量": "500g", "封口方式": "旋盖",
        "关联调配批次": 1,
    })
    assert fill is not None, f"灌装批次创建失败：{missing}"
    fill, _ = fill_svc.run_action(fill["id"], "确认灌装")
    assert fill is not None and fill["status"] == "已确认"

    label_svc = service_for("label_design")
    label, missing = label_svc.create_entry({
        "产品名称": "测试蜂蜜", "配料表": "蜂蜜", "营养成分": "糖80g",
        "关联灌装批次": fill["id"],
    })
    assert label is not None, f"标签创建失败：{missing}"
    label, _ = label_svc.run_action(label["id"], "审核标签")
    assert label is not None and label["status"] == "已确认"
    return fill


def create_qc_report(fill_id: int, conclusion: str) -> dict:
    """登记并签发一张检测报告（轮次由后端按首检/复检规则自动判定）。"""
    qc_svc = service_for("quality_lab")
    report, missing = qc_svc.create_entry({
        "检测项目": "水分、菌落总数", "标准限值": "水分≤20%",
        "实测数值": "水分18%", "判定结论": conclusion,
        "关联灌装批次": fill_id,
    })
    assert report is not None, f"检测报告创建失败：{missing}"
    report, _ = qc_svc.run_action(report["id"], "签发报告")
    assert report is not None and report["status"] == "已确认"
    return report


def create_warehouse_order(fill_id: int, location: str) -> dict:
    """登记一张入库单（不执行确认），返回草稿记录。"""
    wh_svc = service_for("warehouse_honey")
    order, missing = wh_svc.create_entry({
        "入库温度": "22°C", "入库湿度": "55%RH",
        "存放区域": location, "关联灌装批次": fill_id,
    })
    assert order is not None, f"入库单创建失败：{missing}"
    return order
