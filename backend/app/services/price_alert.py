"""变价告警规则领域服务：管理价差阈值与连续触发口径的告警规则，负责变价通知的判定与触发。

数据链路位置：告警判定层，消费比价计算器产出的价差比例与变价历史，
触发结果写入通知渠道并沉淀到变价历史流水。

补算链路：运营在变价历史流水里翻页选中一批待核实变价后，告警规则读取该补算
批次（``consume_backfill_batch``）逐笔判定阈值，并把每一笔实际补算与同一查询
范围里此前已处理的凭据一起写回（``batch_receipt``），形成可核对、可重放的闭环。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app import backfill as backfill_store
from app.services.base import BaseModuleService
from app.store import store


class PriceAlertService(BaseModuleService):
    MODULE = "price_alert"
    ENTITY = "告警规则"
    OPERATION_TERM = "校验"
    LIST_FIELDS = ["规则名称", "监控商品", "价差阈值", "连续次数", "通知渠道"]
    REQUIRED_FIELDS = ["规则名称", "监控商品", "价差阈值"]
    STATUS_ORDER = ["待生效", "已生效", "已关闭"]
    ACTION_RULES = {"启用规则": "已生效", "关闭规则": "已关闭"}
    NEGATIVE_ACTIONS = []

    # ---- 业务扩展：阈值判定与告警触发 ----

    def enable_rule(self, entry_id: int) -> dict[str, Any]:
        """启用告警规则，校验阈值与连续次数口径。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        threshold = str(entry.get("价差阈值", "") or "")
        if not threshold.endswith("%"):
            return {"ok": False, "message": "价差阈值必须以百分号结尾"}
        try:
            value = float(threshold.rstrip("%"))
        except ValueError:
            return {"ok": False, "message": "价差阈值数值无效"}
        if value <= 0:
            return {"ok": False, "message": "价差阈值必须为正数"}
        times = str(entry.get("连续次数", "") or "")
        if not times.isdigit() or int(times) < 1:
            entry["连续次数"] = "3"
        entry["status"] = "已生效"
        entry["pending"] = False
        return {"ok": True, "message": f"规则 {entry.get('规则名称', '')} 已生效"}

    def evaluate_change(self, entry_id: int, ratio: float) -> dict[str, Any]:
        """按规则阈值判定一次变价是否触发告警。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "已生效":
            return {"ok": False, "message": "规则不存在或未生效"}
        threshold = float(str(entry.get("价差阈值", "0%")).rstrip("%") or 0)
        triggered = abs(ratio) * 100 >= threshold
        if triggered:
            entry["pending"] = False
        return {
            "ok": True,
            "message": "阈值判定完成",
            "triggered": triggered,
            "ratio": f"{ratio:.2%}",
            "threshold": entry.get("价差阈值", ""),
            "channel": entry.get("通知渠道", "") if triggered else "",
        }

    def consume_change_history(self, entry_id: int) -> dict[str, Any]:
        """消费待核实的变价记录，累计连续触发次数。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "规则不存在"}
        goods_id = entry.get("监控商品", "")
        pending_rows = [
            h for h in store.rows("change_history")
            if h.get("商品标识") == goods_id and h.get("status") == "待核实"
        ]
        times = int(str(entry.get("连续次数", "3") or 3))
        fired = len(pending_rows) >= times
        for row in pending_rows:
            row["status"] = "已确认" if fired else "待核实"
            row["pending"] = not fired
        return {
            "ok": True,
            "message": "变价记录消费完成",
            "pending_count": len(pending_rows),
            "alert_fired": fired,
        }

    def write_history_receipt(self, entry_id: int, ratio: float) -> dict[str, Any]:
        """把告警触发结果写回变价历史形成闭环回执。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "规则不存在"}
        rows = store.rows("change_history")
        hid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        rows.append({
            "id": hid,
            "商品标识": entry.get("监控商品", ""),
            "旧价格": "基线",
            "新价格": "监控价",
            "变化幅度": f"{ratio:.2%}",
            "发现时间": datetime.now(timezone.utc).isoformat(),
            "status": "已确认",
            "pending": False,
            "abnormal": False,
        })
        return {"ok": True, "message": "告警回执已写入", "history_id": hid}

    def suspend_by_site(self, entry_id: int, site: str) -> dict[str, Any]:
        """站点封禁时联动关闭该站点相关的告警规则。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "规则不存在"}
        banned = any(
            s.get("status") == "已封禁" and s.get("站点域名") == site
            for s in store.rows("shop_site")
        )
        if banned:
            entry["status"] = "已关闭"
            entry["pending"] = False
        return {
            "ok": True,
            "message": "站点封禁联动检查完成",
            "rule_closed": banned,
            "site": site,
        }

    def rule_health(self, entry_id: int) -> dict[str, Any]:
        """统计规则今日触发次数并上报采集量指标。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "规则不存在"}
        today = datetime.now(timezone.utc).date().isoformat()
        fired = sum(
            1 for h in store.rows("change_history")
            if str(h.get("发现时间", "")).startswith(today) and h.get("status") == "已确认"
        )
        return {
            "ok": True,
            "message": "规则健康度统计完成",
            "fired_today": fired,
            "status": entry.get("status"),
        }

    # ---- 补算批次：读取、判定与回执写回 ----

    def consume_backfill_batch(self, entry_id: int, batch_no: str) -> dict[str, Any]:
        """读取变价补算批次，逐笔按阈值判定并写回实际补算与已处理凭据。

        幂等以「规则 × 批次」为粒度：同一规则重复读取只重放既有回执，
        其他生效规则仍可各自读取同一批次、各写一份回执。
        """
        rule = store.find(self.MODULE, entry_id)
        if rule is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        if rule.get("status") != "已生效":
            return {"ok": False, "message": "规则未生效，不能消费补算批次"}
        batch = backfill_store.BATCHES.get(batch_no)
        if batch is None:
            return {"ok": False, "message": f"补算批次 {batch_no} 不存在"}
        rule_id = int(rule.get("id", 0))
        mine = [item for item in batch.get("receipts", []) if item["rule_id"] == rule_id]
        if mine:
            return {
                "ok": True,
                "repeated": True,
                "message": f"批次 {batch_no} 已由规则 {entry_id} 处理，重放既有回执",
                "batch": self._batch_receipt_view(batch, rule),
                "receipts": mine,
            }

        threshold = self._threshold(rule)
        times = self._consecutive(rule)
        goods_id = str(rule.get("监控商品", ""))
        now = backfill_store.business_now_iso()
        receipts: list[dict[str, Any]] = []
        triggered = 0
        # 实际补算：每一笔都写回回执。
        for item in batch["entries"]:
            if goods_id and goods_id != item.get("goods_id"):
                receipts.append(self._receipt(
                    rule, batch, item, outcome="规则不匹配", fired=False, at=now,
                    reason=f"监控商品为 {goods_id}，该笔属于 {item.get('goods_id', '')}",
                ))
                continue
            ratio = self._ratio(item)
            fired = abs(ratio) * 100 >= threshold
            triggered += 1 if fired else 0
            if fired:
                self._confirm(item, batch_no, now)
            receipts.append(self._receipt(
                rule, batch, item, outcome="已触发" if fired else "未达阈值",
                fired=fired, at=now,
                reason=f"价差 {abs(ratio):.2%} / 阈值 {threshold:g}%",
            ))
        # 此前已处理：同一查询范围的凭据一并写回，避免复盘时只看得到本轮。
        for item in batch.get("prior_entries", []):
            receipts.append(self._receipt(
                rule, batch, item, outcome="此前已处理", fired=False, at=now,
                reason=f"批次 {item.get('previous_batch', '')} 已处理，状态 {item.get('status', '')}",
            ))
        batch["alert"] = {
            "rule_id": rule_id,
            "rule_name": rule.get("规则名称", ""),
            "threshold": f"{threshold:g}%",
            "consecutive": times,
            "triggered": triggered,
            "consumed": len(batch["entries"]),
            "prior": len(batch.get("prior_entries", [])),
            "at": now,
        }
        batch.setdefault("alerts", []).append(batch["alert"])
        batch["receipts"] = [*batch.get("receipts", []), *receipts]
        if batch["status"] != "已判定":
            batch["status"] = "已判定"
        for receipt in receipts:
            backfill_store.RECEIPTS.append(receipt)
        backfill_store.add_timeline(
            kind="告警读取补算批次", entry_id=rule_id, batch_no=batch_no,
            detail=f"规则 {rule_id} 判定 {len(batch['entries'])} 笔，触发 {triggered} 笔",
        )
        return {
            "ok": True,
            "repeated": False,
            "message": f"批次 {batch_no} 已判定：实补 {len(batch['entries'])} 笔，触发 {triggered} 笔，附带此前已处理 {len(batch.get('prior_entries', []))} 笔",
            "batch": self._batch_receipt_view(batch, rule),
            "receipts": receipts,
        }

    def batch_receipt(self, entry_id: int, batch_no: str) -> dict[str, Any]:
        """只读查看某批次下本规则写回的回执，供运营核对。"""
        rule = store.find(self.MODULE, entry_id)
        if rule is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        batch = backfill_store.BATCHES.get(batch_no)
        if batch is None:
            return {"ok": False, "message": f"补算批次 {batch_no} 不存在"}
        mine = [item for item in batch["receipts"] if item["rule_id"] == int(rule.get("id", 0))]
        return {
            "ok": True,
            "message": f"批次 {batch_no} 回执共 {len(mine)} 条",
            "batch_no": batch_no,
            "selection_no": batch["selection_no"],
            "filters": batch["filters"],
            "signature": batch["signature"],
            "alert": next(
                (a for a in batch.get("alerts", []) if a["rule_id"] == int(rule.get("id", 0))), None),
            "receipts": mine,
        }

    def _threshold(self, rule: dict[str, Any]) -> float:
        text = str(rule.get("价差阈值", "") or "").strip().rstrip("%")
        try:
            return float(text)
        except ValueError:
            return 0.0

    def _consecutive(self, rule: dict[str, Any]) -> int:
        text = str(rule.get("连续次数", "") or "")
        return int(text) if text.isdigit() and int(text) >= 1 else 1

    def _ratio(self, item: dict[str, Any]) -> float:
        text = str(item.get("ratio", "") or "").strip().rstrip("%")
        try:
            return float(text) / 100
        except ValueError:
            try:
                old = float(item.get("old_price", 0) or 0)
                new = float(item.get("new_price", 0) or 0)
            except (TypeError, ValueError):
                return 0.0
            return (new - old) / old if old > 0 else 0.0

    def _confirm(self, item: dict[str, Any], batch_no: str, at: str) -> None:
        row = store.find("change_history", int(item["entry_id"]))
        if row is None or str(row.get("补算批次", "")) != batch_no:
            return
        row["status"] = "已确认"
        row["pending"] = False
        row["告警回执"] = f"{batch_no}@{at}"

    def _receipt(
        self,
        rule: dict[str, Any],
        batch: dict[str, Any],
        item: dict[str, Any],
        *,
        outcome: str,
        fired: bool,
        at: str,
        reason: str,
    ) -> dict[str, Any]:
        backfill_store._COUNTERS["receipt"] = backfill_store._COUNTERS.get("receipt", 0) + 1
        return {
            "receipt_no": f"RCP-{backfill_store._COUNTERS['receipt']:06d}",
            "rule_id": int(rule.get("id", 0)),
            "rule_name": rule.get("规则名称", ""),
            "batch_no": batch["batch_no"],
            "selection_no": batch["selection_no"],
            "entry_id": int(item["entry_id"]),
            "revision": int(item.get("revision", 0) or 0),
            "goods_id": item.get("goods_id", ""),
            "spec": item.get("spec", ""),
            "occurred_at": item.get("occurred_at", ""),
            "ratio": item.get("ratio", ""),
            "outcome": outcome,
            "fired": fired,
            "reason": reason,
            "channel": rule.get("通知渠道", "") if fired else "",
            "filters": dict(batch["filters"]),
            "signature": batch["signature"],
            "at": at,
        }

    def _batch_receipt_view(self, batch: dict[str, Any], rule: dict[str, Any]) -> dict[str, Any]:
        rule_id = int(rule.get("id", 0))
        return {
            "batch_no": batch["batch_no"],
            "selection_no": batch["selection_no"],
            "filters": batch["filters"],
            "signature": batch["signature"],
            "status": batch["status"],
            "alert": next(
                (a for a in batch.get("alerts", []) if a["rule_id"] == rule_id), None),
            "alerts": list(batch.get("alerts", [])),
            "receipts": [item for item in batch["receipts"] if item["rule_id"] == rule_id],
        }
