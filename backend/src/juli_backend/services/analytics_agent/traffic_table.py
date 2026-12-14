"""B10 (2026-12-11): the traffic set of one or more products, over any window, by code.

"Chỉ số hiển thị và chuyển đổi của A và B 120 ngày": one row per product (the shop when none is
named) and the five registry metrics `routing.TRAFFIC_METRICS` (Lượt xem, Lượt click, CTR, Đơn
hàng, CTOR; labels from the registry through `LabelTable`), each with the previous equal window
and the change.

Rules (why):
- One reader: `DataPort.shop_daily(end, item)` is the per-product daily series the other answers
  use (views / clicks stay NULL where the product has no traffic rows: NULL is not 0).
- Only days with traffic (views and clicks known, day complete) are summed, on both sides of a
  ratio, so CTR and CTOR come from window sums over the same days, never an average of days.
- The window is the one rule of the dashboard (`windows.build_windows`, ending on the newest
  complete data day) with no cap on N. A window that starts before the shop's first traffic day
  answers for the days that exist and says so; a day without traffic rows inside it is missing
  (counted), never 0. The previous window is the equal span before the days answered; with no
  traffic there, no comparison is shown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from juli_backend.services.analytics_agent import fmt, routing
from juli_backend.services.analytics_agent.chains import metric_value
from juli_backend.services.analytics_agent.lookup import fresh_line
from juli_backend.services.analytics_agent.types import DataPort, JevPort, LabelTable
from juli_backend.services.analytics_agent.windows import (
    LAST_N,
    Windows,
    anchor_for,
    build_windows,
    clip_to_freshness,
    explicit_range_of,
    window_meta,
    window_notes_vi,
)

TITLE_VI = "Hiển thị và chuyển đổi"
SHOP_ROW_VI = "Cả shop"
ASK_PRODUCTS_VI = "Gửi tên sản phẩm để xem từng sản phẩm."
NO_TRAFFIC_VI = "Juli chưa có số liệu hiển thị của shop."
MAX_PRODUCTS = 10


@dataclass
class Outcome:
    """What the engine does next: emit `events`, or ask which listing the seller means."""

    events: list[dict[str, Any]] = field(default_factory=list)
    stop: str = "data_answer"
    choice: dict[str, Any] | None = None  # {"options": [...], "dec": {...}}


def _has_traffic(r: dict[str, Any]) -> bool:
    return bool(r.get("complete")) and r.get("views") is not None and r.get("clicks") is not None


def _dm(d: date) -> str:
    return f"{d:%d/%m}"


def _window(intent: dict[str, Any], dec: dict[str, Any], as_of: date, latest: date) -> Windows:
    explicit: tuple[date, date] | None = None
    if intent.get("explicit_from") and intent.get("explicit_to"):
        try:
            explicit = (
                date.fromisoformat(str(intent["explicit_from"])),
                date.fromisoformat(str(intent["explicit_to"])),
            )
        except ValueError:
            explicit = None
    if explicit is None and dec.get("window") == "custom":
        for text in (intent.get("time_phrase"), intent.get("raw_text")):
            if explicit := explicit_range_of(str(text or ""), as_of):
                break
    preset = str(dec.get("window") or LAST_N)
    w = build_windows(
        preset,
        anchor_for(preset, as_of, latest),
        explicit=explicit,
        named_month=intent.get("named_month"),
        n_days=dec.get("n_days"),
    )
    return clip_to_freshness(w, latest)


async def _resolve(
    data: DataPort, jev: JevPort, intent: dict[str, Any], dec: dict[str, Any]
) -> tuple[list[str], dict[str, Any] | None]:
    """The listings the seller named, one by one: ([item ids], None), or the ids so far and the
    choice to ask when a phrase matches several listings or none (the tap resumes with the
    ids and the phrases still to read in `dec`)."""
    ids = list(dec.get("traffic_items") or [])
    if dec.get("item_id") and dec["item_id"] not in ids:
        ids.append(str(dec["item_id"]))
    phrases = list(dec.get("traffic_phrases") or routing.product_phrases(intent))
    while phrases:
        phrase = phrases.pop(0)
        prod, _ = await routing.resolve_product(data, jev, {"product_phrase": phrase})
        if prod["status"] == "found":
            if prod["item_id"] not in ids:
                ids.append(prod["item_id"])
            continue
        options = [
            {"label_vi": o.get("name") or o["item_id"], "value": o["item_id"]}
            for o in prod.get("options", [])
        ]
        return ids, {
            "options": options,
            "dec": {**dec, "item_id": None, "traffic_items": ids, "traffic_phrases": phrases},
        }
    return ids, None


def _cell(
    labels: LabelTable, metric: str, now: float | None, before: float | None, compared: bool
) -> dict[str, Any]:
    cell: dict[str, Any] = {
        "metric": metric,
        "label_vi": labels.metric(metric),
        "value": now,
        "value_vi": fmt.value(metric, now),
    }
    if compared:
        cell["before"] = before
        cell["before_vi"] = fmt.value(metric, before)
        cell["delta"] = fmt.delta(metric, now, before)
    return cell


def _detail(cells: list[dict[str, Any]]) -> str:
    parts = []
    for c in cells[1:]:  # the first metric is the row's value
        text = f"{c['label_vi']} {c['value_vi']}"
        if "before_vi" in c:
            text += f" (kỳ trước {c['before_vi']}, {c['delta']['text_vi']})"
        parts.append(text)
    return " · ".join(parts)


async def run(
    data: DataPort,
    jev: JevPort,
    labels: LabelTable,
    intent: dict[str, Any],
    dec: dict[str, Any],
    as_of: date,
    latest: date | None,
) -> Outcome:
    ids, choice = await _resolve(data, jev, intent, dec)
    if choice is not None:
        return Outcome(stop="needs_choice", choice=choice)
    shop_rows = await data.shop_daily(as_of)
    traffic_days = sorted(r["day"] for r in shop_rows if _has_traffic(r))
    if latest is None or not traffic_days:
        return Outcome(events=[_missing(NO_TRAFFIC_VI)], stop="data_missing")
    w = _window(intent, dec, as_of, latest)
    notes = window_notes_vi(w, latest, as_of)
    first = traffic_days[0]
    start, end = max(w.cur[0], first), w.cur[1]
    if start > end:
        line = f"Shop chỉ có số liệu hiển thị từ {first:%d/%m/%Y}, chưa có trong kỳ này."
        return Outcome(events=[_missing(line)], stop="data_missing")
    span = (end - start).days + 1
    if start > w.cur[0]:
        notes.append(f"Shop chỉ có số liệu hiển thị từ {first:%d/%m/%Y} ({span} ngày).")
    prev = (
        w.prev if start == w.cur[0] else (start - timedelta(days=span), start - timedelta(days=1))
    )
    w.cur, w.prev = (start, end), prev
    complete_days = {r["day"] for r in shop_rows if r.get("complete") and start <= r["day"] <= end}

    scopes: list[tuple[str, str | None]] = [(SHOP_ROW_VI, None)]
    if ids:
        names = await data.item_names(ids[:MAX_PRODUCTS])
        scopes = [(names.get(i, i), i) for i in ids[:MAX_PRODUCTS]]
        if len(ids) > MAX_PRODUCTS:
            notes.append(f"Chỉ hiện {MAX_PRODUCTS} sản phẩm đầu tiên.")
    series = {
        item: [r for r in await data.shop_daily(as_of, item) if _has_traffic(r)]
        for _, item in scopes
    }
    compared = prev is not None and any(
        r["views"] is not None and prev[0] <= r["day"] <= prev[1]
        for rows in series.values()
        for r in rows
    )
    table: list[dict[str, Any]] = []
    for name, item in scopes:
        rows = series[item]
        cells = [
            _cell(
                labels,
                m,
                metric_value(rows, m, start, end),
                metric_value(rows, m, *prev) if compared and prev else None,
                compared,
            )
            for m in routing.TRAFFIC_METRICS
        ]
        row: dict[str, Any] = {
            "label_vi": name,
            "value_vi": cells[0]["value_vi"],
            "detail_vi": _detail(cells),
            "cells": cells,
        }
        if item:
            row["item_id"] = item
            row["link"] = {"kind": "product", "item_id": item}
        table.append(row)
        have = {r["day"] for r in rows if start <= r["day"] <= end}
        if missing := len(complete_days - have):
            notes.append(f"{name}: thiếu số liệu hiển thị {missing} ngày trong kỳ.")
    if compared and prev:
        got = {r["day"] for r in shop_rows if _has_traffic(r) and prev[0] <= r["day"] <= prev[1]}
        if len(got) < (prev[1] - prev[0]).days + 1:
            notes.append(
                f"Kỳ trước chỉ có số liệu hiển thị {len(got)}/{(prev[1] - prev[0]).days + 1} ngày."
            )
    if not ids:
        notes.append(ASK_PRODUCTS_VI)
    answer: dict[str, Any] = {
        "type": "data_answer",
        "kind": "metric_list",
        "title_vi": TITLE_VI,
        "window_vi": w.label(),
        "fresh_vi": fresh_line(latest),
        "stop": "data_answer",
        "columns": [labels.metric(m) for m in routing.TRAFFIC_METRICS],
        "rows": table,
        "compared": compared,
        **window_meta(w, latest),
    }
    if notes:
        answer["notes_vi"] = notes
    return Outcome(events=[answer])


def _missing(text: str) -> dict[str, Any]:
    return {"type": "label", "stop_reason": "data_missing", "text_vi": text, "detail_vi": None}
