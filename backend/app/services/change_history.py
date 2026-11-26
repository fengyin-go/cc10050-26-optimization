"""变价历史流水领域服务：记录商品价格的历次变化供追溯，负责变价确认、误报标记与口径切换沉淀。

数据链路位置：追溯沉淀层，消费比价计算器的价差结果与货币换算器的口径变更，
确认后的变价记录供告警规则与导出通道引用。

分页补算：待核实记录是共享队列，运营按「商品规格 + 发现时间窗」翻页挑选时，
队列可能被同事处置、也可能有迟到记录插进来。这里用快照 + 修订号做稳定分页：

* 冻结一轮快照（``create_selection``），后续翻页只在快照上切片，迟到记录不挤动页码；
* 每条记录带 ``商品规格`` / ``发生时间`` / ``修订``，展示顺序按发生时间与修订排，
  接收先后只作为最后的兜底；
* 提交时逐条复核规格、修订与状态，别的规格或已消费的行不会被吸进来；
* 一轮快照最多生成一个补算批次，重复提交返回原批次、不二次消费。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app import backfill as backfill_store
from app.services.base import BaseModuleService
from app.store import store

SPEC_FIELD = "商品规格"
OCCURRED_FIELD = "发生时间"
FOUND_FIELD = "发现时间"
REVISION_FIELD = "修订"
RECEIVE_FIELD = "接收序号"
ARRIVAL_FIELD = "到达状态"
BATCH_FIELD = "补算批次"
BATCH_REVISION_FIELD = "补算修订"
BATCH_TIME_FIELD = "补算时间"
PENDING = "待核实"
ARRIVED = "已到达"


def as_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


class ChangeHistoryService(BaseModuleService):
    MODULE = "change_history"
    ENTITY = "变价记录"
    OPERATION_TERM = "校验"
    LIST_FIELDS = ["商品标识", "商品规格", "旧价格", "新价格", "变化幅度", "发现时间", "发生时间", "修订"]
    REQUIRED_FIELDS = ["商品标识", "旧价格", "新价格"]
    STATUS_ORDER = ["已确认", "待核实", "误报"]
    ACTION_RULES = {"确认变价": "已确认", "标记误报": "误报"}
    NEGATIVE_ACTIONS = []

    # ---- 展示与资格判定 ----

    def display_order_key(self, row: dict[str, Any]) -> tuple:
        """展示顺序：发生时间 → 修订 → 接收序号 → id，接收先后只做兜底。"""
        occurred = (
            backfill_store.parse_time(row.get(OCCURRED_FIELD))
            or backfill_store.parse_time(row.get(FOUND_FIELD))
            or datetime.max.replace(tzinfo=backfill_store.BUSINESS_TZ)
        )
        return (
            occurred,
            as_int(row.get(REVISION_FIELD), 1),
            as_int(row.get(RECEIVE_FIELD), as_int(row.get("id"))),
            as_int(row.get("id")),
        )

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        rows.sort(key=self.display_order_key)
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """登记变价记录：补齐规格、发生时间、修订与接收序号。

        外部爬虫登记时不一定会立刻给出规格与到达状态，此时按「未归一」、
        「在途」处理，既不进补算，也不会被误当成已到达的待核实记录。
        """
        entry, missing = super().create_entry(values)
        if entry is None:
            return entry, missing
        rows = store.rows(self.MODULE)
        entry[SPEC_FIELD] = values.get(SPEC_FIELD) or entry.get(SPEC_FIELD) or "未归一"
        entry[OCCURRED_FIELD] = values.get(OCCURRED_FIELD) or entry.get(FOUND_FIELD, "")
        entry[REVISION_FIELD] = as_int(values.get(REVISION_FIELD), 1) or 1
        entry[RECEIVE_FIELD] = max(
            (as_int(row.get(RECEIVE_FIELD), as_int(row.get("id"))) for row in rows),
            default=0,
        )
        entry[ARRIVAL_FIELD] = values.get(ARRIVAL_FIELD) or ARRIVED
        entry["status"] = values.get("status") or PENDING
        return entry, []

    def _current_revision(self, row: dict[str, Any]) -> int:
        return as_int(row.get(REVISION_FIELD), 1)

    def _consumed(self, row: dict[str, Any]) -> bool:
        """同一修订已经补算过才算消费；修订变化后视为新事件。"""
        if not row.get(BATCH_FIELD):
            return False
        return as_int(row.get(BATCH_REVISION_FIELD), 0) == self._current_revision(row)

    def _arrived(self, row: dict[str, Any]) -> bool:
        return str(row.get(ARRIVAL_FIELD) or ARRIVED) == ARRIVED

    def _matches_range(self, row: dict[str, Any], filters: dict[str, str]) -> bool:
        """规格精确匹配 + 发现时间窗；别的规格一律不吸进来。"""
        spec = filters.get(SPEC_FIELD, "")
        if spec and str(row.get(SPEC_FIELD, "")) != spec:
            return False
        goods = filters.get("商品标识", "")
        if goods and goods not in str(row.get("商品标识", "")):
            return False
        found = backfill_store.parse_time(row.get(FOUND_FIELD))
        if found is None:
            return False
        lower = backfill_store.parse_time(filters.get("发现时间起"))
        upper = backfill_store.parse_time(filters.get("发现时间止"), end_of_day=True)
        if lower and found < lower:
            return False
        if upper and found > upper:
            return False
        return True

    def _eligible(self, row: dict[str, Any], filters: dict[str, str]) -> bool:
        return (
            row.get("status") == PENDING
            and self._arrived(row)
            and self._matches_range(row, filters)
            and not self._consumed(row)
        )

    # ---- 补算快照与分页 ----

    def create_selection(
        self, raw_filters: dict[str, Any], page_size: int = 20, *,
        resume: bool = True,
    ) -> dict[str, Any]:
        """按规格 + 发现时间窗冻结一轮补算快照，并保存筛选凭据。

        同一签名若上一轮尚未提交，默认续用上一轮快照（``resume=True``）：
        运营在第一屏选了范围、翻到第二屏再回来时，不该丢掉已经勾好的选择，
        也不该让迟到记录把页码重新洗一遍。显式传 ``resume=False`` 才新开一轮。
        """
        filters = backfill_store.normalize_filters(raw_filters)
        if not filters.get(SPEC_FIELD):
            return {"ok": False, "message": "补算必须指定商品规格（款式），否则会吸入其他规格"}
        signature = backfill_store.filter_signature(filters)
        if resume:
            resumable = [
                item for item in backfill_store.SELECTIONS.values()
                if item["signature"] == signature and not item["batch_no"]
            ]
            if resumable:
                latest = max(resumable, key=lambda item: item["created_at"])
                return {
                    "ok": True,
                    "resumed": True,
                    "message": (
                        f"已恢复上次的筛选条件与勾选（{latest['selection_no']}，"
                        f"已选 {len(latest['chosen'])} 条），未重新冻结快照"
                    ),
                    "selection": self.selection_summary(latest),
                    "page": self.selection_page(latest["selection_no"], page=1, size=page_size),
                }
        size = max(1, min(as_int(page_size, 20), 200))
        rows = [
            row for row in store.rows(self.MODULE)
            if self._eligible(row, filters)
        ]
        rows.sort(key=self.display_order_key)
        snapshot = [
            {"id": as_int(row.get("id")), "revision": self._current_revision(row)}
            for row in rows
        ]
        selection_no = backfill_store.next_no("selection", "SEL")
        selection = {
            "selection_no": selection_no,
            "filters": filters,
            "signature": backfill_store.filter_signature(filters),
            "created_at": backfill_store.business_now_iso(),
            "page_size": size,
            "snapshot": snapshot,
            "snapshot_ids": [item["id"] for item in snapshot],
            "revisions": {str(item["id"]): item["revision"] for item in snapshot},
            "chosen": [],
            "consumed": {},
            "batch_no": "",
            "round": 1 + sum(
                1 for s in backfill_store.SELECTIONS.values()
                if s["signature"] == backfill_store.filter_signature(filters)
            ),
        }
        backfill_store.SELECTIONS[selection_no] = selection
        backfill_store.add_timeline(
            kind="冻结补算快照",
            entry_id=0,
            batch_no=selection_no,
            detail=f"{filters.get(SPEC_FIELD, '')} / 快照 {len(snapshot)} 条",
        )
        return {
            "ok": True,
            "message": f"已冻结补算范围，共 {len(snapshot)} 条待核实记录",
            "selection": self.selection_summary(selection),
            "page": self.selection_page(selection_no, page=1, size=size),
        }

    def selection_summary(self, selection: dict[str, Any]) -> dict[str, Any]:
        return {
            "selection_no": selection["selection_no"],
            "filters": selection["filters"],
            "signature": selection["signature"],
            "created_at": selection["created_at"],
            "page_size": selection["page_size"],
            "snapshot_size": len(selection["snapshot"]),
            "chosen": list(selection["chosen"]),
            "consumed_count": len(selection["consumed"]),
            "batch_no": selection["batch_no"],
            "round": selection["round"],
            "submitted": bool(selection["batch_no"]),
            "resume_hint": "使用同一组筛选条件即可继续本轮补算",
        }

    def selection_page(self, selection_no: str, page: int = 1, size: int | None = None) -> dict[str, Any]:
        """在冻结快照上切片；迟到或已处置的记录不挤动页码，只改自己的可补算标记。"""
        selection = backfill_store.SELECTIONS.get(selection_no)
        if selection is None:
            return {"ok": False, "message": f"补算范围 {selection_no} 不存在"}
        page_size = max(1, min(as_int(size, selection["page_size"]), 200))
        snapshot = selection["snapshot"]
        total = len(snapshot)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(max(1, as_int(page, 1)), pages)
        start = (page - 1) * page_size
        filters = selection["filters"]
        items = [
            self._page_item(selection, item, filters)
            for item in snapshot[start:start + page_size]
        ]
        self._prune_choice(selection, filters)
        late = self._late_items(selection, filters)
        return {
            "ok": True,
            "selection_no": selection_no,
            "filters": filters,
            "signature": selection["signature"],
            "total": total,
            "page": page,
            "size": page_size,
            "pages": pages,
            "items": items,
            "chosen": list(selection["chosen"]),
            "selectable_now": [item["id"] for item in self._all_page_items(selection, filters) if item["可补算"]],
            "late": late,
            "late_count": len(late),
            "submitted": bool(selection["batch_no"]),
            "batch_no": selection["batch_no"],
            "resume_filters": filters,
        }

    def _all_page_items(self, selection: dict[str, Any], filters: dict[str, str]) -> list[dict[str, Any]]:
        return [self._page_item(selection, item, filters) for item in selection["snapshot"]]

    def _prune_choice(self, selection: dict[str, Any], filters: dict[str, str]) -> None:
        """把已经不可补算（被别人处置 / 已消费 / 已改修订）的勾选清掉。

        运营翻页回来看到「已选 N 条」时，N 只应包含仍能送去补算的记录。
        """
        if not selection["chosen"] or selection["batch_no"]:
            return
        kept = [
            entry_id for entry_id in selection["chosen"]
            if self._page_item(
                selection,
                {"id": entry_id, "revision": selection["revisions"].get(str(entry_id), 0)},
                filters,
            )["可补算"]
        ]
        selection["chosen"] = kept

    def _page_item(
        self, selection: dict[str, Any], item: dict[str, Any], filters: dict[str, str],
    ) -> dict[str, Any]:
        entry_id = item["id"]
        row = store.find(self.MODULE, entry_id)
        base: dict[str, Any] = {
            "id": entry_id,
            "商品标识": row.get("商品标识", "") if row else "",
            "商品规格": row.get(SPEC_FIELD, "") if row else "",
            "发生时间": row.get(OCCURRED_FIELD, "") if row else "",
            "发现时间": row.get(FOUND_FIELD, "") if row else "",
            "修订": row.get(REVISION_FIELD, item["revision"]) if row else item["revision"],
            "旧价格": row.get("旧价格", "") if row else "",
            "新价格": row.get("新价格", "") if row else "",
            "变化幅度": row.get("变化幅度", "") if row else "",
            "status": row.get("status", "") if row else "已归档",
            "selected": entry_id in selection["chosen"],
        }
        if row is None:
            return {**base, "可补算": False, "归属": "已失效", "说明": "记录已不存在"}
        if str(row.get(SPEC_FIELD, "")) != filters.get(SPEC_FIELD, ""):
            return {**base, "可补算": False, "归属": "本轮外", "说明": "规格已变化，不进入本轮补算"}
        if item["revision"] != self._current_revision(row):
            return {
                **base,
                "可补算": False,
                "归属": "下一轮",
                "说明": f"修订已从 r{item['revision']} 变为 r{self._current_revision(row)}，按新事件归入下一轮",
            }
        if self._consumed(row):
            return {
                **base,
                "可补算": False,
                "归属": "已消费",
                "说明": f"已由批次 {row.get(BATCH_FIELD, '')} 补算",
            }
        if row.get("status") != PENDING:
            return {
                **base,
                "可补算": False,
                "归属": "已处置",
                "说明": f"翻页期间已被处置，当前状态：{row.get('status', '')}",
            }
        return {**base, "可补算": True, "归属": "本轮", "说明": "可送入本轮补算"}

    def _late_items(self, selection: dict[str, Any], filters: dict[str, str]) -> list[dict[str, Any]]:
        """落在同一查询范围、但没进本轮快照的变价，一律归入下一轮。

        包括快照冻结后才到达的、尚未送达仍在途的、以及修订号已变化的记录，
        这样运营能明确看到「这一条本次不补、下次归它」，而不是凭空消失。
        """
        frozen = set(selection["snapshot_ids"])
        late: list[dict[str, Any]] = []
        for row in store.rows(self.MODULE):
            entry_id = as_int(row.get("id"))
            if entry_id in frozen:
                continue
            if row.get("status") != PENDING or not self._matches_range(row, filters):
                continue
            arrived = self._arrived(row)
            if arrived and self._consumed(row):
                continue
            late.append({
                "id": entry_id,
                "商品标识": row.get("商品标识", ""),
                "商品规格": row.get(SPEC_FIELD, ""),
                "发生时间": row.get(OCCURRED_FIELD, ""),
                "发现时间": row.get(FOUND_FIELD, ""),
                "修订": self._current_revision(row),
                "旧价格": row.get("旧价格", ""),
                "新价格": row.get("新价格", ""),
                "变化幅度": row.get("变化幅度", ""),
                "status": row.get("status", ""),
                "可补算": False,
                "归属": "下一轮" if arrived else "在途",
                "说明": (
                    "快照冻结后到达，未进入本轮；下一轮补算可选中"
                    if arrived else "尚未送达，送达后归入下一轮补算"
                ),
            })
        late.sort(key=lambda item: (
            backfill_store.parse_time(item.get("发生时间"))
            or datetime.max.replace(tzinfo=backfill_store.BUSINESS_TZ),
            item["id"],
        ))
        return late

    def choose(self, selection_no: str, ids: list[Any], selected: bool = True) -> dict[str, Any]:
        """跨页勾选：只记录选择，不消费；不可补算的行给出说明。"""
        selection = backfill_store.SELECTIONS.get(selection_no)
        if selection is None:
            return {"ok": False, "message": f"补算范围 {selection_no} 不存在"}
        if selection["batch_no"]:
            return {"ok": False, "message": f"本轮已生成补算批次 {selection['batch_no']}，不能重新勾选"}
        chosen = set(selection["chosen"])
        filters = selection["filters"]
        accepted: list[int] = []
        rejected: list[dict[str, Any]] = []
        for raw_id in ids or []:
            entry_id = as_int(raw_id, -1)
            if entry_id not in selection["snapshot_ids"]:
                row = store.find(self.MODULE, entry_id)
                if row is not None and str(row.get(SPEC_FIELD, "")) != filters.get(SPEC_FIELD, ""):
                    rejected.append({
                        "id": entry_id,
                        "reason": f"规格不符（{row.get(SPEC_FIELD, '')}），不能吸入本轮",
                    })
                else:
                    rejected.append({"id": entry_id, "reason": "不在本轮快照范围"})
                continue
            item = self._page_item(
                selection,
                {"id": entry_id, "revision": selection["revisions"].get(str(entry_id), 0)},
                filters,
            )
            if not item["可补算"]:
                chosen.discard(entry_id)
                rejected.append({"id": entry_id, "reason": item["说明"]})
                continue
            if selected:
                chosen.add(entry_id)
            else:
                chosen.discard(entry_id)
            accepted.append(entry_id)
        selection["chosen"] = sorted(chosen)
        backfill_store.add_timeline(
            kind="调整补算选择",
            entry_id=0,
            batch_no=selection_no,
            detail=f"{'选中' if selected else '取消'} {len(accepted)} 条",
        )
        return {
            "ok": True,
            "message": f"已{'选中' if selected else '取消'} {len(accepted)} 条",
            "selection_no": selection_no,
            "chosen": list(selection["chosen"]),
            "accepted": accepted,
            "rejected": rejected,
        }

    # ---- 提交与批次 ----

    def submit_selection(self, selection_no: str, ids: list[Any] | None = None) -> dict[str, Any]:
        """把本轮真正选中的事件消费成补算批次；同一轮重复提交不再消费。"""
        selection = backfill_store.SELECTIONS.get(selection_no)
        if selection is None:
            return {"ok": False, "message": f"补算范围 {selection_no} 不存在"}
        if selection["batch_no"]:
            batch = backfill_store.BATCHES.get(selection["batch_no"], {})
            return {
                "ok": True,
                "repeated": True,
                "message": f"本轮已生成批次 {selection['batch_no']}，重复提交只返回原批次，不重复消费",
                "batch": self.batch_detail(selection["batch_no"]),
                "consumed": [],
                "rejected": [{"id": item["entry_id"], "reason": "同一查询范围已消费"} for item in batch.get("entries", [])],
            }
        filters = selection["filters"]
        requested = [as_int(value, -1) for value in ids] if ids else list(selection["chosen"])
        requested = list(dict.fromkeys(requested))
        if not requested:
            return {
                "ok": False,
                "message": "本轮还没有真正选中的事件，未生成批次（补算只消费显式选中的记录）",
                "consumed": [],
                "rejected": [],
                "selection": self.selection_summary(selection),
            }
        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for entry_id in requested:
            if entry_id not in selection["snapshot_ids"]:
                row = store.find(self.MODULE, entry_id)
                reason = "不在本轮快照范围"
                if row is not None and str(row.get(SPEC_FIELD, "")) != filters.get(SPEC_FIELD, ""):
                    reason = f"规格不符（{row.get(SPEC_FIELD, '')}），不能吸入本轮"
                rejected.append({"id": entry_id, "reason": reason})
                continue
            item = self._page_item(
                selection,
                {"id": entry_id, "revision": selection["revisions"].get(str(entry_id), 0)},
                filters,
            )
            if not item["可补算"]:
                rejected.append({"id": entry_id, "reason": item["说明"]})
                continue
            row = store.find(self.MODULE, entry_id)
            if row is None:
                rejected.append({"id": entry_id, "reason": "记录已不存在"})
                continue
            accepted.append({
                "entry_id": entry_id,
                "revision": self._current_revision(row),
                "goods_id": row.get("商品标识", ""),
                "spec": row.get(SPEC_FIELD, ""),
                "occurred_at": row.get(OCCURRED_FIELD, ""),
                "found_at": row.get(FOUND_FIELD, ""),
                "old_price": row.get("旧价格", ""),
                "new_price": row.get("新价格", ""),
                "ratio": row.get("变化幅度", ""),
                "status_at_submit": row.get("status", ""),
            })
        if not accepted:
            stale = {item["id"] for item in rejected}
            selection["chosen"] = [
                entry_id for entry_id in selection["chosen"] if entry_id not in stale
            ]
            self._prune_choice(selection, filters)
            return {
                "ok": False,
                "message": "本轮没有真正选中的可补算事件，未生成批次",
                "consumed": [],
                "rejected": rejected,
                "selection": self.selection_summary(selection),
            }
        batch_no = backfill_store.next_no("batch", "BF")
        now = backfill_store.business_now_iso()
        prior = self._prior_entries(selection, batch_no)
        batch = {
            "batch_no": batch_no,
            "selection_no": selection_no,
            "filters": dict(filters),
            "signature": selection["signature"],
            "created_at": now,
            "entries": accepted,
            "prior_entries": prior,
            "status": "待告警",
            "alert": None,
            "alerts": [],
            "receipts": [],
        }
        backfill_store.BATCHES[batch_no] = batch
        for item in accepted:
            row = store.find(self.MODULE, item["entry_id"])
            if row is None:
                continue
            row[BATCH_FIELD] = batch_no
            row[BATCH_REVISION_FIELD] = str(item["revision"])
            row[BATCH_TIME_FIELD] = now
            selection["consumed"][str(item["entry_id"])] = {
                "revision": item["revision"],
                "batch_no": batch_no,
                "at": now,
            }
            backfill_store.add_timeline(
                kind="补算消费", entry_id=item["entry_id"], batch_no=batch_no,
                detail=f"r{item['revision']} / {item['spec']}",
            )
        selection["batch_no"] = batch_no
        return {
            "ok": True,
            "repeated": False,
            "message": f"已生成补算批次 {batch_no}，实补 {len(accepted)} 条，此前已处理 {len(prior)} 条",
            "batch": self.batch_detail(batch_no),
            "consumed": accepted,
            "rejected": rejected,
            "selection": self.selection_summary(selection),
        }

    def _prior_entries(self, selection: dict[str, Any], batch_no: str) -> list[dict[str, Any]]:
        """同一查询范围里此前批次已经处理过的凭据，供告警回执一并写回。

        只按「规格 + 发现时间窗」判定同一范围，不按页码或接收顺序，
        因此翻页期间被同事处置、或上一轮已补算的记录都能被正确带上。
        """
        filters = selection["filters"]
        prior: list[dict[str, Any]] = []
        for row in store.rows(self.MODULE):
            previous_batch = str(row.get(BATCH_FIELD) or "")
            if not previous_batch or previous_batch == batch_no:
                continue
            if not self._matches_range(row, filters):
                continue
            prior.append({
                "entry_id": as_int(row.get("id")),
                "revision": as_int(row.get(BATCH_REVISION_FIELD), 0),
                "goods_id": row.get("商品标识", ""),
                "spec": row.get(SPEC_FIELD, ""),
                "occurred_at": row.get(OCCURRED_FIELD, ""),
                "previous_batch": previous_batch,
                "outcome": "此前已处理",
                "status": row.get("status", ""),
            })
        prior.sort(key=lambda item: (item["occurred_at"], item["entry_id"]))
        return prior

    def batch_detail(self, batch_no: str) -> dict[str, Any] | None:
        batch = backfill_store.BATCHES.get(batch_no)
        if batch is None:
            return None
        return {
            **batch,
            "consumed_count": len(batch["entries"]),
            "prior_count": len(batch["prior_entries"]),
            "receipt_count": len(batch["receipts"]),
            "filters": dict(batch["filters"]),
        }

    def list_selections(self, limit: int = 20) -> list[dict[str, Any]]:
        """最近用过的筛选条件，运营返回页面时可以据此恢复。"""
        selections = sorted(
            backfill_store.SELECTIONS.values(),
            key=lambda item: (item["created_at"], item["selection_no"]),
            reverse=True,
        )
        return [self.selection_summary(item) for item in selections[:limit]]

    # ---- 到达与修订 ----

    def deliver_change(self, entry_id: int) -> dict[str, Any]:
        """迟到变价送达：从在途转为已到达，进入下一轮补算可见范围。"""
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        if self._arrived(row):
            return {"ok": True, "message": "变价已到达，无需重复送达", "entry": row}
        row[ARRIVAL_FIELD] = ARRIVED
        row["到达时间"] = backfill_store.business_now_iso()
        row[RECEIVE_FIELD] = max(
            (as_int(item.get(RECEIVE_FIELD), as_int(item.get("id"))) for item in store.rows(self.MODULE)),
            default=0,
        ) + 1
        backfill_store.add_timeline(
            kind="迟到变价送达", entry_id=entry_id, detail=str(row.get("商品标识", "")),
        )
        return {
            "ok": True,
            "message": f"变价 {row.get('商品标识', '')} 已送达，归入下一轮补算",
            "entry": row,
        }

    def revise_change(
        self, entry_id: int, old_price: float, new_price: float, occurred_at: str | None = None,
    ) -> dict[str, Any]:
        """实际修订：价格或发生时间变化时修订号 +1，旧轮次的消费不再覆盖新修订。"""
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        if old_price <= 0:
            return {"ok": False, "message": "旧价格必须为正数"}
        ratio = (new_price - old_price) / old_price
        row["旧价格"] = old_price
        row["新价格"] = new_price
        row["变化幅度"] = f"{ratio:.2%}"
        row[REVISION_FIELD] = self._current_revision(row) + 1
        row[OCCURRED_FIELD] = occurred_at or row.get(OCCURRED_FIELD) or backfill_store.business_now_iso()
        row["修订时间"] = backfill_store.business_now_iso()
        row["status"] = PENDING
        row["pending"] = True
        backfill_store.add_timeline(
            kind="变价修订", entry_id=entry_id, detail=f"r{row[REVISION_FIELD]}",
        )
        return {
            "ok": True,
            "message": f"变价已修订为 r{row[REVISION_FIELD]}，下一轮按新修订补算",
            "entry": row,
            "revision": row[REVISION_FIELD],
        }

    # ---- 业务扩展：变价确认与追溯 ----

    def confirm_change(self, entry_id: int) -> dict[str, Any]:
        """确认一次变价并校验价格口径有效。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在"}
        try:
            old_price = float(entry.get("旧价格", "0") or 0)
            new_price = float(entry.get("新价格", "0") or 0)
        except ValueError:
            return {"ok": False, "message": "旧价格/新价格数值无效"}
        if old_price <= 0:
            return {"ok": False, "message": "旧价格必须为正数"}
        ratio = (new_price - old_price) / old_price
        entry["变化幅度"] = f"{ratio:.2%}"
        entry["status"] = "已确认"
        entry["pending"] = False
        return {
            "ok": True,
            "message": "变价已确认",
            "ratio": f"{ratio:.2%}",
            "goods": entry.get("商品标识", ""),
        }

    def mark_false_positive(self, entry_id: int, reason: str) -> dict[str, Any]:
        """标记误报并回写告警规则联动关闭。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": "变价记录不存在"}
        entry["status"] = "误报"
        entry["pending"] = False
        goods_id = entry.get("商品标识", "")
        closed = 0
        for rule in store.rows("price_alert"):
            if rule.get("监控商品") == goods_id and rule.get("status") == "已生效":
                rule["status"] = "已关闭"
                rule["pending"] = False
                closed += 1
        return {
            "ok": True,
            "message": f"误报已标记: {reason}",
            "closed_rules": closed,
        }

    def query_by_goods(self, goods_id: str, status: str | None = None) -> dict[str, Any]:
        """按商品查询变价历史并支持状态过滤。"""
        rows = [r for r in store.rows(self.MODULE) if r.get("商品标识") == goods_id]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        rows.sort(key=self.display_order_key, reverse=True)
        return {
            "ok": True,
            "message": "变价历史查询完成",
            "goods": goods_id,
            "count": len(rows),
            "records": [
                {
                    "old": r.get("旧价格", ""),
                    "new": r.get("新价格", ""),
                    "ratio": r.get("变化幅度", ""),
                    "found_at": r.get("发现时间", ""),
                    "occurred_at": r.get(OCCURRED_FIELD, ""),
                    "revision": r.get(REVISION_FIELD, 1),
                }
                for r in rows[:10]
            ],
        }

    def sync_currency_switch(self, goods_id: str, old_price: float, new_price: float) -> dict[str, Any]:
        """货币口径切换时重新核算变价幅度。"""
        if old_price <= 0:
            return {"ok": False, "message": "旧价格无效"}
        ratio = (new_price - old_price) / old_price
        affected = 0
        for row in store.rows(self.MODULE):
            if row.get("商品标识") == goods_id and row.get("status") == "已确认":
                row["变化幅度"] = f"{ratio:.2%}"
                row["发现时间"] = datetime.now(timezone.utc).isoformat()
                affected += 1
        return {
            "ok": True,
            "message": "口径切换已同步变价幅度",
            "affected": affected,
            "ratio": f"{ratio:.2%}",
        }

    def pending_for_alert(self, goods_id: str) -> dict[str, Any]:
        """把待核实记录交给告警规则消费。"""
        rows = [
            r for r in store.rows(self.MODULE)
            if r.get("商品标识") == goods_id and r.get("status") == "待核实"
        ]
        if not rows:
            return {"ok": False, "message": "没有待核实的变价记录", "count": 0}
        return {
            "ok": True,
            "message": "待核实记录已移交告警规则",
            "count": len(rows),
            "goods": goods_id,
        }

    def history_stats(self, days: int = 7) -> dict[str, Any]:
        """输出变价历史统计快照。"""
        rows = store.rows(self.MODULE)
        confirmed = sum(1 for r in rows if r.get("status") == "已确认")
        false_pos = sum(1 for r in rows if r.get("status") == "误报")
        return {
            "ok": True,
            "message": "变价统计完成",
            "total": len(rows),
            "confirmed": confirmed,
            "false_positive": false_pos,
            "pending": len(rows) - confirmed - false_pos,
        }
