"""质量检测领域服务：对灌装批次进行质量检测，关联灌装批次和标签均需已确认。

检测报告分「首检」「复检」两种身份，同批次复检合格不覆盖首检记录，
二者作为独立报告长期保留。只有已确认且判定合格的正式报告才能作为
成品仓储的放行依据（判定规则集中在 quality_rules 模块）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.quality_rules import FIRST_INSPECTION, REINSPECTION
from app.store import store


class QualityLabService(BaseModuleService):
    MODULE = "quality_lab"
    ENTITY = "检测报告"
    OPERATION_TERM = "签发报告"
    LIST_FIELDS = ["检测项目", "标准限值", "实测数值", "判定结论", "检测轮次", "关联灌装批次", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["检测项目", "标准限值", "实测数值", "关联灌装批次"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签发报告": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def validate_create(self, values: dict[str, Any]) -> tuple[bool, str]:
        fill_id = values.get("关联灌装批次")
        if fill_id is not None:
            try:
                fid = int(fill_id)
            except (ValueError, TypeError):
                return False, f"关联灌装批次 ID 无效：{fill_id}"
            if not store.exists("filling_line", fid):
                return False, f"关联灌装批次 {fid} 不存在或已被撤回"

            # 检查标签是否已有对应的审核记录
            label_records = store.find_by_field("label_design", "关联灌装批次", str(fid))
            if not label_records:
                return False, f"灌装批次 {fid} 尚未提交标签审核，请先完成标签设计"

            # 检测轮次：复检必须建立在该批次已有首检的前提下，首检/复检各自身份独立
            requested_round = str(values.get("检测轮次") or "").strip()
            if requested_round and requested_round not in (FIRST_INSPECTION, REINSPECTION):
                return False, f"检测轮次只能是「{FIRST_INSPECTION}」或「{REINSPECTION}」：{requested_round}"
            existing_rounds = [
                row
                for row in store.find_by_field("quality_lab", "关联灌装批次", str(fid))
                if row.get("status") != "已撤回"
            ]
            if requested_round == REINSPECTION:
                if not any(row.get("检测轮次") == FIRST_INSPECTION for row in existing_rounds):
                    return False, f"灌装批次 {fid} 尚无首检报告，复检报告必须在首检之后登记"
            if requested_round == FIRST_INSPECTION and any(
                row.get("检测轮次") == FIRST_INSPECTION for row in existing_rounds
            ):
                return False, f"灌装批次 {fid} 已有首检报告，再次检测必须登记为复检"
        return True, ""

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """创建报告时补全检测轮次：显式指定以校验结果为准，否则按首检/复检历史自动判定。"""
        fill_id = values.get("关联灌装批次")
        if fill_id is not None:
            try:
                fid = int(fill_id)
            except (ValueError, TypeError):
                return super().create_entry(values)
            requested_round = str(values.get("检测轮次") or "").strip()
            if requested_round:
                # validate_create 已校验过该轮次合法（如复检必须先有首检）
                values = {**values, "检测轮次": requested_round}
            else:
                existing = [
                    row
                    for row in store.find_by_field("quality_lab", "关联灌装批次", str(fid))
                    if row.get("status") != "已撤回"
                ]
                round_value = (
                    REINSPECTION
                    if any(row.get("检测轮次") == FIRST_INSPECTION for row in existing)
                    else FIRST_INSPECTION
                )
                values = {**values, "检测轮次": round_value}
        return super().create_entry(values)

    def validate_action(self, entry: dict[str, Any], action: str) -> tuple[bool, str]:
        if action == "签发报告":
            fill_id = entry.get("关联灌装批次")
            if fill_id is not None:
                try:
                    fid = int(fill_id)
                except (ValueError, TypeError):
                    return False, f"关联灌装批次 ID 无效：{fill_id}"
                if not store.exists_confirmed("filling_line", fid):
                    return False, f"关联灌装批次 {fid} 未确认，请先确认灌装批次后再签发报告"

                # 检查标签是否已审核通过
                label_records = store.find_by_field("label_design", "关联灌装批次", str(fid))
                if not any(r.get("status") == "已确认" for r in label_records):
                    return False, f"灌装批次 {fid} 的标签尚未审核通过，请先完成标签审核后再签发检测报告"
        return True, ""
