"""The registry-driven metric tool of the Chat tool loop (batch 9, owner G1).

The tool's schema is GENERATED from `services/metrics/registry.py` (`METRICS`) and the capability
table (`SCOPES`): every registry metric that can be measured on a scope is in the enum, so a
metric added to the registry reaches Chat with no change here. No formula lives in this module:
a value is the registry's own `compute.evaluate` over the scope's components; the reader only
supplies components (sums over the window's days). A component that is missing on any day of the
window is unknown for the window ("—", never 0, never a partial sum), and a metric that needs it is
`None`: the loop then answers with the one refusal line (`refusal_line`).

Pure over a `ComponentReader`; the service-backed reader (`DataPortReader`) only maps the readers
Chat already holds (`DataPort`) to component ids.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Protocol

from juli_backend.core.money import ZERO, opt_decimal
from juli_backend.services.analytics_agent.facts import SHOP_SCOPE, window_key
from juli_backend.services.metrics import capabilities
from juli_backend.services.metrics import compute as metric_compute
from juli_backend.services.metrics.registry import METRICS, Unit

TOOL_NAME = "read_metric"
#: ETL-G4 (D693): the agent day tables (basket mix, order value bands, product pairs, sales by
#: hour, pack prices): the same typed reads as the lookup kinds, code-rendered
AGENT_TOOL_NAME = "read_agent_table"
MAX_DAYS = 400

#: the scopes a seller names (capabilities.SCOPES ids): shop, product, channel (organic, ads,
#: affiliate, KOL), ads line (DVHT Sản phẩm / Shop+, Livestream, Khác), programme, voucher
SCOPE_IDS = tuple(capabilities.SCOPES)


def metric_ids() -> tuple[str, ...]:
    """Every registry metric that can be measured on at least one scope (live: read per call)."""
    return tuple(m for m in METRICS if capabilities.scopes_for(m))


def tool_schema() -> dict[str, Any]:
    """The `read_metric` tool, built from the registry and the capability table on every call."""
    ids = metric_ids()
    catalogue = "; ".join(
        f"{m} = {METRICS[m].label_vi}" + (" (cộng theo ngày)" if METRICS[m].summable else "")
        for m in ids
    )
    return {
        "name": TOOL_NAME,
        "description": (
            "Đọc MỘT chỉ số của shop theo phạm vi và kỳ. Mọi con số trong câu trả lời phải đến từ "
            "kết quả của công cụ này. Chỉ số: " + catalogue
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "metric": {"type": "string", "enum": list(ids)},
                "scope": {
                    "type": "string",
                    "enum": list(SCOPE_IDS),
                    "description": "; ".join(
                        f"{s.id} = {s.label_vi}" for s in capabilities.SCOPES.values()
                    ),
                },
                "start": {"type": "string", "description": "YYYY-MM-DD, ngày đầu của kỳ"},
                "end": {"type": "string", "description": "YYYY-MM-DD, ngày cuối của kỳ"},
                "item_id": {"type": "string", "description": "mã sản phẩm, chỉ khi scope=product"},
                "per_day": {
                    "type": "boolean",
                    "description": "true = thêm chuỗi theo ngày (chỉ số cộng được)",
                },
            },
            "required": ["metric", "scope", "start", "end"],
        },
    }


def agent_tool_schema() -> dict[str, Any]:
    """The `read_agent_table` tool: one of `gold_reads.AGENT_KINDS` over a period (ETL-G4)."""
    from juli_backend.services.analytics_agent import gold_reads
    from juli_backend.services.analytics_agent.labels import AGENT_NAMES_VI
    from juli_backend.services.analytics_agent.lookup import AGENT_TITLES

    kinds = "; ".join(f"{k} = {AGENT_NAMES_VI[AGENT_TITLES[k]][1]}" for k in gold_reads.AGENT_KINDS)
    return {
        "name": AGENT_TOOL_NAME,
        "description": (
            "Đọc số liệu đơn theo giỏ, mức giá trị đơn, mua kèm, giờ đặt hoặc quy cách gói của "
            "shop (số đã tính sẵn, đủ cách tính). Loại: " + kinds
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(gold_reads.AGENT_KINDS)},
                "start": {"type": "string", "description": "YYYY-MM-DD, ngày đầu của kỳ"},
                "end": {"type": "string", "description": "YYYY-MM-DD, ngày cuối của kỳ"},
                "item_id": {"type": "string", "description": "mã sản phẩm (không bắt buộc)"},
            },
            "required": ["kind", "start", "end"],
        },
    }


async def run_agent_tool(
    data: Any,
    args: dict[str, Any],
    latest: date | None,
    emit: Any,
) -> dict[str, Any]:
    """One `read_agent_table` call: the answer the lookup kind gives (the same code), emitted as
    its data_answer card, and its text for the model. A period past the newest complete day, or
    one with no stored row, is the one `no_data` refusal line."""
    from juli_backend.services.analytics_agent import gold_reads
    from juli_backend.services.analytics_agent.labels import AGENT_NAMES_VI
    from juli_backend.services.analytics_agent.lookup import AGENT_TITLES, agent_answer, fresh_line

    kind = str(args.get("kind") or "")
    try:
        a, b = date.fromisoformat(str(args["start"])), date.fromisoformat(str(args["end"]))
    except (KeyError, ValueError):
        return {"error": "start / end phải là YYYY-MM-DD"}
    if kind not in gold_reads.AGENT_KINDS:
        return {"error": "loại số liệu không có trong danh sách"}
    if b < a or (b - a).days >= MAX_DAYS:
        return {"error": "kỳ không hợp lệ"}
    line = f"Juli chưa có số liệu {AGENT_NAMES_VI[AGENT_TITLES[kind]][0]} cho {period_vi(a, b)}."
    if latest is None or b > latest:
        return {"no_data": True, "kind": kind, "refusal_vi": line}
    out: dict[str, Any] = {
        "type": "data_answer",
        "kind": kind,
        "window_vi": period_vi(a, b),
        "fresh_vi": fresh_line(latest),
    }
    await agent_answer(
        out, data, kind, (a, b), str(args["item_id"]) if args.get("item_id") else None
    )
    if not out["rows"]:
        return {"no_data": True, "kind": kind, "refusal_vi": str(out["lead_vi"])}
    await emit(out)
    text = [str(out["title_vi"]), str(out.get("lead_vi") or "")]
    text += [
        " · ".join(str(x) for x in (r["label_vi"], r["value_vi"], r.get("detail_vi")) if x)
        for r in out["rows"]
    ]
    text += [str(n) for n in out.get("notes_vi", [])] + [str(out.get("fresh_vi") or "")]
    return {"kind": kind, "period_vi": period_vi(a, b), "text_vi": "\n".join(t for t in text if t)}


# ------------------------------------------------------------------ reader port

Comps = dict[str, Decimal | None]


@dataclass
class ScopeRead:
    """What a reader holds for one scope and window: components per day, window-level components
    (a figure the screens only give for the whole window) and derived values handed in."""

    days: dict[date, Comps] = field(default_factory=dict)
    window: Comps = field(default_factory=dict)
    given: dict[str, Decimal | None] = field(default_factory=dict)


class ComponentReader(Protocol):
    async def read(self, scope: str, item_id: str | None, a: date, b: date) -> ScopeRead | None:
        """None = the reader has nothing for this scope."""
        ...


def _window_comps(read: ScopeRead, a: date, b: date) -> Comps:
    """Σ of the days per component; unknown when any day lacks it; window-level values win."""
    span = [a + timedelta(days=i) for i in range((b - a).days + 1)]
    ids: set[str] = set()
    for d in read.days.values():
        ids |= set(d)
    out: Comps = {}
    for cid in ids:
        vals = [(read.days.get(day) or {}).get(cid) for day in span]
        known = [v for v in vals if v is not None]
        out[cid] = sum(known, ZERO) if len(known) == len(vals) else None
    out.update(read.window)
    return out


def _evaluate(metric_id: str, comps: Comps, read: ScopeRead, as_of: date) -> Any:
    """The registry's value (rounded by its rule); None when the formula is not computable."""
    try:
        raw = metric_compute.raw_value(metric_id, comps, as_of=as_of, given=read.given or None)
    except (KeyError, ValueError, TypeError):
        return None
    if raw is None:
        return None
    return metric_compute.round_value(METRICS[metric_id].rounding, raw)


# ------------------------------------------------------------------ formats


def format_value(metric_id: str, v: Any) -> str | None:
    """The seller-facing text of a registry value, by the registry unit (no per-metric table)."""
    from juli_backend.services.analytics_agent import fmt

    if v is None:
        return None
    unit = METRICS[metric_id].unit
    if isinstance(v, date):
        return f"{v:%d/%m}"
    f = float(v)
    if unit is Unit.vnd:
        return fmt.integer(f) + " đ"
    if unit is Unit.ratio:
        return fmt.decimal(100 * f, 1) + " %"
    if unit is Unit.pct_points:
        return fmt.decimal(f, 1) + " điểm %"
    if unit is Unit.x:
        return fmt.decimal(f, 2)
    return fmt.integer(f)


def period_vi(a: date, b: date) -> str:
    return f"{a:%d/%m} – {b:%d/%m}" if a != b else f"{a:%d/%m}"


def refusal_line(metric_id: str, scope: str, a: date, b: date) -> str:
    """G2: the ONE line when there is no figure for a metric / scope / period."""
    label = METRICS[metric_id].label_vi if metric_id in METRICS else metric_id
    sc = capabilities.SCOPES[scope].label_vi if scope in capabilities.SCOPES else scope
    return f"Juli chưa có số liệu {label} cho {sc} {period_vi(a, b)}."


# ------------------------------------------------------------------ the tool


async def run_tool(
    reader: ComponentReader, args: dict[str, Any], latest: date | None
) -> dict[str, Any]:
    """One `read_metric` call -> the tool result the model reads. `no_data: True` carries the
    refusal line and no figure."""
    metric_id, scope = str(args.get("metric") or ""), str(args.get("scope") or "")
    try:
        a, b = date.fromisoformat(str(args["start"])), date.fromisoformat(str(args["end"]))
    except (KeyError, ValueError):
        return {"error": "start / end phải là YYYY-MM-DD"}
    if metric_id not in METRICS or scope not in capabilities.SCOPES:
        return {"error": "chỉ số hoặc phạm vi không có trong danh sách"}
    if b < a or (b - a).days >= MAX_DAYS:
        return {"error": "kỳ không hợp lệ"}
    line = refusal_line(metric_id, scope, a, b)
    no_data = {"no_data": True, "metric": metric_id, "scope": scope, "refusal_vi": line}
    if (latest is not None and b > latest) or not capabilities.measurable(scope, metric_id):
        return no_data
    item = str(args["item_id"]) if args.get("item_id") else None
    if scope == "product" and item is None:
        return {"error": "scope=product cần item_id"}
    read = await reader.read(scope, item, a, b)
    if read is None:
        return no_data
    comps = _window_comps(read, a, b)
    value = _evaluate(metric_id, comps, read, b)
    if value is None:
        return no_data
    out: dict[str, Any] = {
        "metric": metric_id,
        "label_vi": METRICS[metric_id].label_vi,
        "scope": scope,
        "scope_key": SHOP_SCOPE if scope == "shop" else f"{scope}:{item}" if item else scope,
        "window": window_key(a, b),
        "period_vi": period_vi(a, b),
        "value": str(value),
        "value_vi": format_value(metric_id, value),
    }
    if args.get("per_day") and METRICS[metric_id].summable:
        series = []
        for day in sorted(d for d in read.days if a <= d <= b):
            v = _evaluate(metric_id, dict(read.days[day]), ScopeRead(given={}), day)
            if v is not None:
                series.append({"day_vi": f"{day:%d/%m}", "value_vi": format_value(metric_id, v)})
        out["per_day"] = series
    return out


# ------------------------------------------------------------------ the service-backed reader

#: scope -> the traffic sources it sums (channel scopes read `source_daily`)
CHANNEL_SOURCES: dict[str, tuple[str, ...] | None] = {
    "ads": ("ads",),
    "affiliate": ("lien_ket",),
    "organic": None,  # every source that is in the total, less ads and affiliate
}
#: ads-line scope -> the key of `DataPort.ad_lines`
AD_LINE_KEYS = {
    "dvht_product": "ads_product",
    "dvht_shop": "ads_shop",
    "ads_live": "ads_livestream",
    "ads_other": "ads_other",
}
_DAY_COLS = {
    "gmv": "gmv",
    "orders": "orders",
    "units": "units",
    "views": "views",
    "clicks": "clicks",
    "ads_spend": "ads_spend",
    "ads_gmv": "ads_gmv_platform",
}


class DataPortReader:
    """Maps what `DataPort` already reads to component ids. It never computes a metric; a scope or
    component it cannot fill is absent, so the metric refuses ("—", never 0)."""

    def __init__(self, data: Any, platform: str = "shopee") -> None:
        self.data = data
        self.platform = platform

    async def read(self, scope: str, item_id: str | None, a: date, b: date) -> ScopeRead | None:
        if scope in ("shop", "product"):
            return await self._shop(item_id if scope == "product" else None, a, b)
        if scope in CHANNEL_SOURCES:
            return await self._channel(scope, a, b)
        if scope in AD_LINE_KEYS:
            return await self._ad_line(AD_LINE_KEYS[scope], a, b)
        if scope == "voucher":
            return await self._voucher(a, b)
        return None  # programmes, KOL, campaigns: no reader yet -> the one refusal line

    async def _shop(self, item: str | None, a: date, b: date) -> ScopeRead | None:
        rows = [
            r for r in await self.data.shop_daily(b, item) if a <= r["day"] <= b and r["complete"]
        ]
        if not rows:
            return None
        read = ScopeRead(
            days={
                r["day"]: {cid: opt_decimal(r.get(col)) for col, cid in _DAY_COLS.items()}
                for r in rows
            }
        )
        if item is None:
            lines = await self.data.cost_lines(a, b, None)
            nr = opt_decimal(lines.get("net_revenue"))
            if nr is not None:
                read.window["net_revenue"] = nr
            for k in ("cost_ads", "cost_affiliate", "cost_offers"):
                if lines.get(k) is not None:
                    read.given[k] = opt_decimal(lines[k])
            for k in ("margin_gross", "margin_contribution"):  # Tổng quan's kpis, in points
                if lines.get(f"{k}_pct") is not None:
                    read.given[k] = Decimal(str(lines[f"{k}_pct"])) / 100
            sp = (await self.data.overview(a, b)).get("shop_profit") or {}
            if sp.get("profit") is not None:
                read.given["profit"] = opt_decimal(sp["profit"])
            if sp.get("margin_pct") is not None:  # the shop margin Tổng quan shows, in points
                read.given["margin"] = Decimal(str(sp["margin_pct"])) / 100
        return read

    async def _channel(self, scope: str, a: date, b: date) -> ScopeRead | None:
        from juli_backend.services.metrics.registry import Platform, counts_in_total

        rows = [r for r in await self.data.source_daily(a, b, None) if a <= r["day"] <= b]
        want = CHANNEL_SOURCES[scope]
        if want is None:
            rows = [
                r
                for r in rows
                if r["source"] not in ("ads", "lien_ket")
                and counts_in_total(Platform(self.platform), r["source"])
            ]
        else:
            rows = [r for r in rows if r["source"] in want]
        if not rows:
            return None
        days: dict[date, Comps] = {}
        for r in rows:
            d = days.setdefault(r["day"], {c: ZERO for c in ("gmv", "orders", "views", "clicks")})
            for c in ("gmv", "orders", "views", "clicks"):
                v = opt_decimal(r.get(c))
                acc = d[c]
                d[c] = None if v is None or acc is None else acc + v
        return ScopeRead(days=days)

    async def _ad_line(self, key: str, a: date, b: date) -> ScopeRead | None:
        lines = await self.data.ad_lines(a, b)
        row = (lines or {}).get(key)
        if row is None:
            return None
        return ScopeRead(
            window={
                "ads_spend": opt_decimal(row.get("spend")),
                "ads_gmv_platform": opt_decimal(row.get("gmv")),
                "ads_orders": opt_decimal(row.get("orders")),
            }
        )

    async def _voucher(self, a: date, b: date) -> ScopeRead | None:
        v = await self.data.voucher_figures(a, b)
        if not v:
            return None
        return ScopeRead(
            window={
                "gmv": opt_decimal(v.get("gmv")),
                "orders": opt_decimal(v.get("orders")),
                "offer_voucher": opt_decimal(v.get("cost")),
            },
            given={"cost_offer_voucher": opt_decimal(v.get("cost"))},
        )
