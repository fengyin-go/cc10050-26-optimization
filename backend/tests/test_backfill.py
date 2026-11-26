"""补算链路回归：快照分页、跨页勾选、幂等消费与告警回执。

直接调用领域服务，不依赖 HTTP；用标准库 unittest 即可运行：
    cd backend && python -m unittest discover -s tests -v
"""
from __future__ import annotations

import copy
import unittest

from app import backfill
from app.services import service_for
from app.store import store


class BackfillTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.snapshot = {name: copy.deepcopy(store.rows(name)) for name in store.module_names()}
        backfill.reset()
        self.history = service_for("change_history")
        self.alert = service_for("price_alert")
        self.filters = {
            "商品规格": "128G 黑色",
            "发现时间起": "2026-11-26 00:00",
            "发现时间止": "2026-11-26 12:00",
        }

    def tearDown(self) -> None:
        for name, rows in self.snapshot.items():
            store._tables[name] = rows
        backfill.reset()

    def test_snapshot_keeps_page_stable_when_late_row_arrives(self) -> None:
        created = self.history.create_selection(self.filters, page_size=2)
        selection_no = created["selection"]["selection_no"]
        first_page_ids = [item["id"] for item in created["page"]["items"]]

        self.history.deliver_change(5)  # H32 在翻页期间到达
        page = self.history.selection_page(selection_no, page=1, size=2)

        self.assertEqual(first_page_ids, [item["id"] for item in page["items"]])
        self.assertIn(5, [item["id"] for item in page["late"]])
        self.assertNotIn(5, [item["id"] for item in page["items"]])

    def test_other_spec_cannot_be_selected(self) -> None:
        created = self.history.create_selection(self.filters, page_size=10)
        selection_no = created["selection"]["selection_no"]
        result = self.history.choose(selection_no, [1, 6])
        self.assertEqual(result["chosen"], [1])
        self.assertEqual(result["rejected"][0]["id"], 6)

    def test_concurrently_handled_row_is_not_consumed(self) -> None:
        created = self.history.create_selection(self.filters, page_size=10)
        selection_no = created["selection"]["selection_no"]
        self.history.choose(selection_no, [1])
        self.history.run_action(1, "确认变价")
        result = self.history.submit_selection(selection_no)
        self.assertFalse(result["ok"])
        self.assertIsNone(store.find("change_history", 1).get("补算批次"))

    def test_selected_event_is_consumed_once(self) -> None:
        created = self.history.create_selection(self.filters, page_size=10)
        selection_no = created["selection"]["selection_no"]
        self.history.choose(selection_no, [1])
        first = self.history.submit_selection(selection_no)
        self.assertTrue(first["ok"])
        batch_no = first["batch"]["batch_no"]
        self.assertEqual([item["entry_id"] for item in first["batch"]["entries"]], [1])

        repeat = self.history.submit_selection(selection_no)
        self.assertTrue(repeat["repeated"])
        self.assertEqual(repeat["consumed"], [])
        self.assertEqual(store.find("change_history", 1)["补算批次"], batch_no)

        # 同范围新开一轮：H31 已消费，不会再次出现。
        second = self.history.create_selection(self.filters, resume=False, page_size=10)
        visible = {item["id"] for item in second["page"]["items"]} | {
            item["id"] for item in second["page"]["late"]
        }
        self.assertNotIn(1, visible)
        rejected = self.history.choose(second["selection"]["selection_no"], [1])
        self.assertTrue(rejected["rejected"])

    def test_alert_rule_writes_receipts_for_actual_and_prior_entries(self) -> None:
        created = self.history.create_selection(self.filters, page_size=10)
        selection_no = created["selection"]["selection_no"]
        self.history.choose(selection_no, [1])
        batch = self.history.submit_selection(selection_no)["batch"]
        result = self.alert.consume_backfill_batch(2, batch["batch_no"])
        self.assertTrue(result["ok"])
        self.assertEqual(
            {item["entry_id"] for item in result["receipts"]},
            {1, 8},  # 实际补算的 H31 + 同范围此前已处理的 H38
        )
        called_again = self.alert.consume_backfill_batch(2, batch["batch_no"])
        self.assertTrue(called_again["repeated"])
        self.assertEqual(len(called_again["receipts"]), 2)

    def test_revision_opens_a_new_event(self) -> None:
        created = self.history.create_selection(self.filters, page_size=10)
        selection_no = created["selection"]["selection_no"]
        self.history.choose(selection_no, [1])
        self.history.submit_selection(selection_no)
        self.history.revise_change(1, 1999.0, 1859.0)
        again = self.history.create_selection(self.filters, resume=False, page_size=10)
        visible = {item["id"] for item in again["page"]["items"]}
        self.assertIn(1, visible)
        item = next(i for i in again["page"]["items"] if i["id"] == 1)
        self.assertEqual(item["修订"], 3)


if __name__ == "__main__":
    unittest.main()
