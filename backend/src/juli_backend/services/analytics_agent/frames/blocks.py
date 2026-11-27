"""PROTOTYPE block library (owner #125): the pieces a framed answer is assembled from. Code builds
every block and every figure; a block is plain data (kind, title, rows / lines) that a page or
the chat UI renders. Each block hands its rendered figures to the frame's `SlotRules`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from juli_backend.services.analytics_agent.frames.validator import SlotRules


@dataclass
class Block:
    #: facts | per_order | by_group | options | campaigns | cards | assumptions | slot | text
    kind: str
    title: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    note: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "title": self.title,
            "columns": self.columns,
            "rows": self.rows,
            "lines": self.lines,
            "note": self.note,
            **({"extra": self.extra} if self.extra else {}),
        }

    def hand_to(self, rules: SlotRules) -> None:
        for r in self.rows:
            rules.hand(*r)
        rules.hand(*self.lines)


def facts_table(title: str, rows: list[tuple[str, str]], note: str | None = None) -> Block:
    return Block("facts", title, ["", ""], [[a, b] for a, b in rows], note=note)


def per_order_with_without(title: str, columns: list[str], rows: list[list[str]]) -> Block:
    return Block("per_order", title, columns, rows)


def by_group_total(title: str, columns: list[str], rows: list[list[str]], note: str) -> Block:
    return Block("by_group", title, columns, rows, note=note)


def options(
    title: str, columns: list[str], rows: list[list[str]], recommendation: str, card: dict[str, Any]
) -> Block:
    return Block("options", title, columns, rows, lines=[recommendation], extra={"card": card})


def campaign_table(
    title: str, columns: list[str], rows: list[list[str]], note: str | None
) -> Block:
    return Block("campaigns", title, columns, rows, note=note)


def card_list(title: str, cards: list[dict[str, str]]) -> Block:
    """One line per card: title, Δ lợi nhuận / ngày or "Chưa ước tính được" + reason; Nháp."""
    return Block(
        "cards",
        title,
        ["Thẻ", "Δ lợi nhuận / ngày", "Trạng thái"],
        [[c["title"], c["delta"], c.get("status", "Nháp")] for c in cards],
        lines=[c["note"] for c in cards if c.get("note")],
    )


def explain(title: str, lines: list[str]) -> Block:
    return Block("text", title, lines=lines)


def assumptions(lines: list[str]) -> Block:
    return Block("assumptions", "Giả định", lines=lines)


def slot(title: str, sentence: str, source: str) -> Block:
    return Block("slot", title, lines=[sentence], extra={"source": source})


def render_text(blocks: list[Block]) -> str:
    """Plain text of a framed answer (the bank / a log)."""
    out: list[str] = []
    for b in blocks:
        out.append(f"## {b.title}")
        if b.rows:
            if b.columns and any(b.columns):
                out.append(" | ".join(b.columns))
            out += [" | ".join(r) for r in b.rows]
        out += b.lines
        if b.note:
            out.append(f"({b.note})")
    return "\n".join(out)


__all__ = [
    "Block",
    "assumptions",
    "by_group_total",
    "campaign_table",
    "card_list",
    "explain",
    "facts_table",
    "options",
    "per_order_with_without",
    "render_text",
    "slot",
]
