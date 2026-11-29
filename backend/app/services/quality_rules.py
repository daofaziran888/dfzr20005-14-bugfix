"""质检-入库放行规则：收货只承认「最新一张已确认且判定合格」的正式报告。

历史背景：仓储侧曾经只判断报告状态是否为「已确认」，导致质检工作台判定
不合格的批次在入库页面被错误放行。本模块把「正式合格结论」固化为唯一的
放行依据，待确认报告、不合格报告、未填写合格结论的报告一律不能放行。
"""
from __future__ import annotations

from typing import Any

from app.store import store

FIRST_INSPECTION = "首检"
REINSPECTION = "复检"
ROUND_ORDER = [FIRST_INSPECTION, REINSPECTION]


def is_qualified_conclusion(conclusion: Any) -> bool:
    """判定结论是否为正式合格。

    「不合格」包含「合格」字样，必须显式排除；空白结论视为没有合格判定。
    """
    text = str(conclusion or "").strip()
    return bool(text) and "合格" in text and "不合格" not in text


def reports_for_batch(fill_id: int) -> list[dict[str, Any]]:
    """返回灌装批次当前仍有效的检测报告（不含已撤回），保留首检/复检各自身份。"""
    return [
        row
        for row in store.find_by_field("quality_lab", "关联灌装批次", str(fill_id))
        if row.get("status") != "已撤回"
    ]


def latest_confirmed_report(fill_id: int) -> dict[str, Any] | None:
    """最新一张已确认报告：正式签发的报告以 ID 最大者为当前有效版本。"""
    confirmed = [
        row for row in reports_for_batch(fill_id) if row.get("status") == "已确认"
    ]
    if not confirmed:
        return None
    return max(confirmed, key=lambda row: int(row.get("id", 0)))


def qualified_release_report(fill_id: int) -> dict[str, Any] | None:
    """可作为入库放行依据的报告：最新已确认报告，且判定结论为正式合格。

    首检不合格后复检合格时，取到的是复检报告；若最新报告是不合格，则
    即使历史上存在合格首检也不得放行。
    """
    report = latest_confirmed_report(fill_id)
    if report is not None and is_qualified_conclusion(report.get("判定结论")):
        return report
    return None


def release_block_reason(fill_id: int) -> str:
    """说明当前为什么不能放行，便于入库页面给出与质检工作台一致的说法。"""
    active = reports_for_batch(fill_id)
    if not active:
        return f"灌装批次 {fill_id} 尚未完成质量检测，请先签发检测报告"
    latest = max(active, key=lambda row: int(row.get("id", 0)))
    report_code = latest.get("登记编号") or f"报告ID {latest.get('id')}"
    if latest.get("status") != "已确认":
        return (
            f"灌装批次 {fill_id} 的最新检测报告（{report_code}）处于"
            f"「{latest.get('status')}」，待确认报告不能作为放行依据，请先正式签发"
        )
    if not is_qualified_conclusion(latest.get("判定结论")):
        return (
            f"灌装批次 {fill_id} 的最新检测报告（{report_code}）判定结论为"
            f"「{latest.get('判定结论') or '未填写合格结论'}」，无正式合格判定，"
            "不合格报告不能作为放行依据，请等待合格复检后再办理入库"
        )
    return ""
