"""Public types and ports of the analytics agent (CONTRACT.md, T1 public API)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from juli_backend.services.analytics_agent.gold_reads import AgentRead

AgentEvent = dict[str, Any]

#: the one reason a TikTok shop's voucher / affiliate / KOL / ad-line reader gives: Juli has no
#: source for it, so the answer is unknown, never 0 (T2)
TIKTOK_UNKNOWN_REASON = "tiktok_source_missing"


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class Template:
    key: str
    label_vi: str
    chain: str
    metric: str
    #: a template's fixed window (owner #113); the engine widens it to 30 days only when these 7
    #: days hold no data
    window: str = "last_7d_vs_prev_7d"
    allows_card_any_stop: bool = True


TEMPLATES: tuple[Template, ...] = (
    Template("improve_gmv", "Cải thiện GMV", "gmv_change", "gmv"),
    Template("improve_margin", "Cải thiện biên lợi nhuận", "profit_change", "margin"),
    Template("improve_conversion", "Cải thiện tỷ lệ chuyển đổi", "ctor_change", "ctor"),
    Template("reduce_cost", "Giảm chi phí", "cost_change", "cost_ratio"),
    Template("increase_visibility", "Tăng lượt hiển thị", "ctr_change", "views"),
)
TEMPLATE_BY_KEY = {t.key: t for t in TEMPLATES}


@dataclass(frozen=True)
class AskRequest:
    shop_id: uuid.UUID
    platform: Literal["shopee", "tiktok"]
    text: str | None = None
    template: str | None = None
    choice: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    as_of: date | None = None
    open_card: str | None = None  # code of the card the seller has open (T4 explain)
    #: owner #136/#138: the conversation's recent answers' kept step-4 results, latest first
    #: (`followup.keep`); a follow-up is answered from the one it refers to
    previous: list[dict[str, Any]] | None = None


class LLMPort(Protocol):
    async def parse(
        self, system: str, tool: dict[str, Any], user: str
    ) -> tuple[dict[str, Any] | None, Usage]: ...

    def stream_text(self, system: str, user: str) -> AsyncIterator[str]: ...

    async def text(self, system: str, user: str) -> tuple[str, Usage]: ...

    async def agent(
        self,
        system: str,
        tools: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        *,
        force_tool: str | None = None,
    ) -> tuple[list[dict[str, Any]], Usage]:
        """One turn of a tool loop: the assistant's content blocks (text / tool_use)."""
        ...


class JevPort(Protocol):
    async def ask(
        self, state: dict[str, Any], questions: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, dict[str, Any]], Usage]: ...


class EventSink(Protocol):
    async def emit(self, event: AgentEvent) -> None: ...


@dataclass
class AnswerResult:
    events: list[AgentEvent] = field(default_factory=list)
    stop_reasons: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    routing: list[dict[str, Any]] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)  # full engine card JSON per draft_ref


class DataPort(Protocol):
    """Read-only data the chains need. The shop is bound by the implementation, never by a model."""

    async def shop_daily(self, end: date, item: str | None = None) -> list[dict[str, Any]]: ...
    async def scope_ids(self) -> dict[str, str | None]:
        """Whose figures: {"platform", "business_id"} (D467: carried in every tool result)."""
        ...

    async def last_complete_day(self, end: date) -> date | None:
        """The newest complete shop day on or before `end` (`facts.anchor`, R1)."""
        ...

    async def source_daily(
        self, a: date, b: date, item: str | None = None
    ) -> list[dict[str, Any]]: ...
    async def product_daily(self, a: date, b: date) -> list[dict[str, Any]]: ...
    async def item_names(self, ids: list[str]) -> dict[str, str]: ...
    async def catalog_search(self, phrase: str) -> list[dict[str, Any]]: ...
    async def stock_events(self, a: date, b: date) -> list[dict[str, Any]]: ...
    async def stock_needs(self) -> list[dict[str, Any]]: ...
    async def market_price(self, item_id: str) -> dict[str, Any] | None: ...
    async def open_cards(self) -> list[dict[str, Any]]: ...
    async def plan_month(self) -> dict[str, Any] | None: ...
    async def overview(self, a: date, b: date) -> dict[str, Any]: ...
    async def metric_view(
        self, metric: str, a: date, b: date, item: str | None
    ) -> dict[str, Any]: ...
    async def cost_lines(self, a: date, b: date, item: str | None = None) -> dict[str, Any]: ...
    async def cost_lines_pair(
        self, a1: date, b1: date, a0: date, b0: date, item: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]: ...
    async def critical(self, a: date, b: date) -> dict[str, Any]: ...
    async def product_profit(self, item: str, a: date, b: date) -> dict[str, Any] | None: ...
    async def product_profit_rows(self, a: date, b: date) -> list[dict[str, Any]]: ...
    async def entity_totals(
        self, kind: str, a: date, b: date, item: str | None = None
    ) -> dict[str, Any]: ...
    async def voucher_figures(self, a: date, b: date) -> dict[str, Any] | None: ...
    async def programme_costs(self, a: date, b: date) -> dict[str, Any] | None: ...
    async def campaign_rows(self, a: date, b: date) -> list[dict[str, Any]]: ...
    async def budget_days(self, a: date, b: date) -> list[dict[str, Any]]: ...
    async def ad_lines(self, a: date, b: date) -> dict[str, dict[str, Any]] | None: ...
    async def ads_period(self, a: date, b: date) -> dict[str, Any] | None: ...
    async def ads_known(self, a: date, b: date) -> bool: ...
    async def agent_read(self, kind: str, a: date, b: date, item: str | None = None) -> AgentRead:
        """ETL-G4: one agent-table read (`gold_reads.AGENT_KINDS`) of the shop's stored days."""
        ...


class CardEnginePort(Protocol):
    def allowed_kinds(self, metric: str) -> tuple[str, ...]: ...

    def needs_item(self, kind: str) -> bool: ...

    async def engine_card(self, kind: str, item: str | None, as_of: date) -> dict[str, Any]: ...

    async def build_custom(self, spec: dict[str, Any], as_of: date) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LabelTable:
    """Per-platform Vietnamese labels (sources, metrics, kinds). Unknown source codes -> "Khác"."""

    platform: str
    sources: dict[str, str]
    metrics: dict[str, str]
    kinds: dict[str, str]

    def source(self, code: str) -> str:
        return self.sources.get(code, "Khác")

    def metric(self, code: str) -> str:
        return self.metrics.get(code, code)

    def kind(self, code: str) -> str:
        return self.kinds.get(code, code)
