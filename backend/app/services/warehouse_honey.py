"""成品仓储领域服务：收货条件是「正式合格结论」，而不是报告已确认。

修复点：
1. 登记入库时只认最新一张已确认且判定合格的检测报告，待确认/不合格报告
   一律不能放行（规则在 quality_rules 模块统一维护）。
2. 每张入库单保存「当批入库判定」与放行瞬间的报告快照，回执可追回实际
   放行依据，即使后续报告发生变化也不影响已办理结果的核定。
3. 同一库位、同一灌装批次只允许一张已生效（已确认）的入库单占用，重提
   入库按幂等处理，不会重复占用库位。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.quality_rules import qualified_release_report, release_block_reason
from app.store import store


class WarehouseHoneyService(BaseModuleService):
    MODULE = "warehouse_honey"
    ENTITY = "仓储记录"
    OPERATION_TERM = "登记入库"
    LIST_FIELDS = [
        "入库温度", "入库湿度", "存放区域", "保质期限", "关联灌装批次",
        "当批入库判定", "关联放行报告", "放行依据快照", "仓库实际确认", "实际是否入库",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["入库温度", "入库湿度", "存放区域", "关联灌装批次"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记入库": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    @staticmethod
    def build_release_snapshot(report: dict[str, Any]) -> str:
        """把放行瞬间引用的报告固化成快照文本，供入库回执长期追溯。"""
        report_code = report.get("登记编号") or f"报告ID {report.get('id')}"
        return (
            f"报告ID:{report.get('id')} | 报告编号:{report_code} | "
            f"检测轮次:{report.get('检测轮次', '')} | 判定结论:{report.get('判定结论', '')} | "
            f"签发状态:{report.get('status', '')}"
        )

    def _effective_warehouse_rows(self, *, exclude_id: int | None = None) -> list[dict[str, Any]]:
        """当前真正占着库位的入库单：已确认且未撤回（办理结果已生效一次）。"""
        return [
            row for row in store.rows(self.MODULE)
            if row.get("status") == "已确认" and row.get("id") != exclude_id
        ]

    def validate_create(self, values: dict[str, Any]) -> tuple[bool, str]:
        fill_id = values.get("关联灌装批次")
        if fill_id is not None:
            try:
                fid = int(fill_id)
            except (ValueError, TypeError):
                return False, f"关联灌装批次 ID 无效：{fill_id}"
            if not store.exists("filling_line", fid):
                return False, f"关联灌装批次 {fid} 不存在或已被撤回"
        return True, ""

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记时先给出当批入库判定；没有正式合格结论也允许登记并保留窗口等复检。"""
        entry, missing = super().create_entry(values)
        if entry is None:
            return entry, missing
        try:
            fid = int(entry["关联灌装批次"])
        except (ValueError, TypeError):
            fid = None
        report = qualified_release_report(fid) if fid is not None else None
        if report is not None:
            report_code = report.get("登记编号") or f"报告ID {report.get('id')}"
            entry["当批入库判定"] = f"准予入库（依据{report.get('检测轮次', '')}报告 {report_code}）"
        else:
            reason = release_block_reason(fid) if fid is not None else "关联灌装批次无效"
            entry["当批入库判定"] = f"暂不准予入库：{reason}"
        entry["关联放行报告"] = report.get("id") if report is not None else ""
        entry["放行依据快照"] = self.build_release_snapshot(report) if report is not None else ""
        entry["仓库实际确认"] = "待确认，未实际入库"
        entry["实际是否入库"] = "否"
        return entry, []

    def validate_action(self, entry: dict[str, Any], action: str) -> tuple[bool, str]:
        if action == "登记入库":
            fill_id = entry.get("关联灌装批次")
            try:
                fid = int(fill_id)
            except (ValueError, TypeError):
                return False, f"关联灌装批次 ID 无效：{fill_id}"
            if not store.exists_confirmed("filling_line", fid):
                return False, f"关联灌装批次 {fid} 未确认，请先确认灌装批次后再入库"

            # 核心修复：必须存在「已确认 + 判定合格」的最新正式报告才放行。
            report = qualified_release_report(fid)
            if report is None:
                return False, release_block_reason(fid)

            # 库位唯一：同一库位只允许一张已生效入库单占用（待确认/草稿不占位）。
            location = str(entry.get("存放区域") or "").strip()
            for occupied in self._effective_warehouse_rows(exclude_id=entry.get("id")):
                if location and str(occupied.get("存放区域") or "").strip() == location:
                    return False, (
                        f"库位「{location}」已被入库单 {occupied.get('id')} 占用"
                        f"（灌装批次 {occupied.get('关联灌装批次')}），不能重复安排入库"
                    )

            # 批次唯一：同一灌装批次只能有一张实际入库的入库单。
            for occupied in self._effective_warehouse_rows(exclude_id=entry.get("id")):
                if str(occupied.get("关联灌装批次")) == str(fid):
                    return False, (
                        f"灌装批次 {fid} 已由入库单 {occupied.get('id')} 实际入库，"
                        "同一批次的办理结果只能生效一次"
                    )
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 幂等：同一张入库单的办理结果只能生效一次，重复点击直接回执，不重复占库位。
        entry = store.find(self.MODULE, entry_id)
        if (
            entry is not None
            and action == "登记入库"
            and entry.get("status") == "已确认"
            and entry.get("实际是否入库") == "是"
        ):
            return entry, (
                f"入库单 {entry_id} 已办理入库并生效，无需重复办理；"
                f"实际库位：{entry.get('存放区域')}，放行依据：{entry.get('放行依据快照')}"
            )
        result, message = super().run_action(entry_id, action)
        if result is None:
            return result, message
        if action == "登记入库":
            try:
                fid = int(result["关联灌装批次"])
            except (ValueError, TypeError):
                fid = None
            report = qualified_release_report(fid) if fid is not None else None
            # 放行瞬间固化当批入库判定与实际依据，报告日后变化也能追回本次回执。
            if report is not None:
                report_code = report.get("登记编号") or f"报告ID {report.get('id')}"
                result["关联放行报告"] = report.get("id")
                result["放行依据快照"] = self.build_release_snapshot(report)
                result["当批入库判定"] = (
                    f"准予入库（依据{report.get('检测轮次', '')}报告 {report_code}）"
                )
            result["仓库实际确认"] = f"已实际确认入库，库位：{result.get('存放区域')}"
            result["实际是否入库"] = "是"
        return result, message

    def release_receipt(self, entry_id: int) -> dict[str, Any] | None:
        """入库回执：追回作出放行时引用的实际报告及其当时结论。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        report = None
        report_id = entry.get("关联放行报告")
        if report_id not in (None, ""):
            try:
                report = store.find("quality_lab", int(report_id))
            except (ValueError, TypeError):
                report = None
        return {
            "入库单ID": entry.get("id"),
            "入库单编号": entry.get("登记编号"),
            "关联灌装批次": entry.get("关联灌装批次"),
            "存放区域": entry.get("存放区域"),
            "入库单当前状态": entry.get("status"),
            "当批入库判定": entry.get("当批入库判定"),
            "仓库实际确认": entry.get("仓库实际确认"),
            "实际是否入库": entry.get("实际是否入库"),
            "关联放行报告ID": entry.get("关联放行报告"),
            "放行依据快照": entry.get("放行依据快照"),
            "放行报告当前内容": report,
        }
