"""变价补算的筛选凭据、快照与回执存储。

变价历史流水的分页有两个天然坑：

* 列表按「接收先后」排序，翻页时任何迟到记录都会把后面的行整体挤后一格，
  运营在第一屏看到的行到了第二屏会重复出现或直接漏掉；
* 待处理记录是共享队列，翻页期间别人处置掉一条，页码对应的内容就变了。

所以补算不靠页码裸查，而是先按「商品规格 + 时间范围」冻结一轮快照
（``snapshot_ids``），后续翻页只在这份快照上切片；新到达的记录单独列为
「迟到变价」，归属下一轮。每一轮提交都会落一份筛选凭据（``filters`` +
``signature``）和逐笔回执，供告警规则读取、复盘和幂等重放。

这里只用进程内字典保存，和 ``app/store.py`` 的内存仓库保持同一口径。
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

# 业务时区：站点价格与运营看的都是北京时间，带时区的 ISO 字符串统一折算到这里。
BUSINESS_TZ = timezone(timedelta(hours=8))

SELECTIONS: dict[str, dict[str, Any]] = {}
BATCHES: dict[str, dict[str, Any]] = {}
# 告警规则写回的回执：一笔实际补算 × 一条生效规则 = 一条回执。
RECEIPTS: list[dict[str, Any]] = []
# 状态变更流水，便于运营核对「谁在翻页期间处理了哪一条」。
TIMELINE: list[dict[str, Any]] = []

_COUNTERS = {"selection": 0, "batch": 0, "receipt": 0}


def business_now() -> datetime:
    """当前业务时间（带 +08:00 时区）。"""
    return datetime.now(BUSINESS_TZ)


def business_now_iso() -> str:
    return business_now().isoformat(timespec="seconds")


def parse_time(value: Any, *, end_of_day: bool = False) -> datetime | None:
    """把外部传入的时间解析成带时区的 datetime。

    支持 ``2026-11-26``、``2026-11-26 11:30``、``2026-11-26T11:30:00``、
    带 ``Z`` / ``+08:00`` 的 ISO 串。不带时区的输入按业务时区解释，
    纯日期作为上界时按当天 23:59:59.999999 处理，避免「到中午」被解析成零点。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.max if end_of_day else time.min)
    else:
        text = str(value).strip()
        if not text:
            return None
        if len(text) <= 10 and "-" in text:
            try:
                parsed = datetime.combine(
                    date.fromisoformat(text), time.max if end_of_day else time.min)
            except ValueError:
                return None
        else:
            normalized = text.replace("Z", "+00:00")
            try:
                parsed = datetime.fromisoformat(normalized)
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BUSINESS_TZ)
    return parsed.astimezone(BUSINESS_TZ)


def next_no(kind: str, prefix: str) -> str:
    """生成可读的递增编号，例如 ``SEL-20261126-0001``。"""
    _COUNTERS[kind] = _COUNTERS.get(kind, 0) + 1
    return f"{prefix}-{business_now():%Y%m%d}-{_COUNTERS[kind]:04d}"


def normalize_filters(raw: dict[str, Any] | None) -> dict[str, str]:
    """归一筛选条件的中英文别名，去掉空值，保证同一条件得到同一签名。"""
    aliases = {
        "spec": "商品规格",
        "style": "商品规格",
        "款式": "商品规格",
        "商品规格": "商品规格",
        "goods": "商品标识",
        "商品标识": "商品标识",
        "found_from": "发现时间起",
        "发现时间起": "发现时间起",
        "time_from": "发现时间起",
        "时间起": "发现时间起",
        "发现时间止": "发现时间止",
        "found_to": "发现时间止",
        "time_to": "发现时间止",
        "时间止": "发现时间止",
        "occurred_from": "发生时间起",
        "发生时间起": "发生时间起",
        "occurred_to": "发生时间止",
        "发生时间止": "发生时间止",
    }
    canonical = {
        "商品规格", "商品标识", "发现时间起", "发现时间止", "发生时间起", "发生时间止",
    }
    normalized: dict[str, str] = {}
    for key, value in (raw or {}).items():
        name = aliases.get(str(key), str(key))
        if name not in canonical:
            continue
        text = "" if value is None else str(value).strip()
        if text:
            normalized[name] = text
    return normalized


def filter_signature(filters: dict[str, str]) -> str:
    """筛选凭据签名：同规格 + 同时间窗才算同一查询范围。"""
    return json.dumps(filters, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def add_timeline(*, kind: str, entry_id: int, batch_no: str = "",
                 actor: str = "运营", detail: str = "") -> None:
    """记录一条补算/处置流水，供回执与并发核对使用。"""
    TIMELINE.append({
        "id": len(TIMELINE) + 1,
        "kind": kind,
        "entry_id": entry_id,
        "batch_no": batch_no,
        "actor": actor,
        "detail": detail,
        "at": business_now_iso(),
    })


def reset() -> None:
    """清空补算内存态；测试与本地演示重置时使用。"""
    SELECTIONS.clear()
    BATCHES.clear()
    RECEIPTS.clear()
    TIMELINE.clear()
    for key in _COUNTERS:
        _COUNTERS[key] = 0
