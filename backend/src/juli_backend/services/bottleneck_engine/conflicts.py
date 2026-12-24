"""Rule 4 and rule 7: attach strategies, hide the ones that worsen another open signal."""

from __future__ import annotations

from dataclasses import replace

from .inputs import EngineInput, HiddenStrategy, Signal
from .strategies import CONFLICTS, SIGNAL_OF_METRIC, strategies_for


def attach_strategies(inp: EngineInput, signals: list[Signal]) -> list[Signal]:
    by_item: dict[str | None, set[str]] = {}
    for s in signals:
        by_item.setdefault(s.key.item_id if s.key.level == "product" else None, set()).add(
            s.key.metric
        )
    out = []
    for s in signals:
        cat = s.strategies or strategies_for(s.key.metric, inp.platform)
        if s.key.level == "shop":
            out.append(replace(s, strategies=cat))
            continue
        others = by_item[s.key.item_id] - {s.key.metric}
        shown, hidden = [], []
        for st in cat:
            worsened = sorted(
                {m for tag in st.trade_off for m in CONFLICTS.get(tag, ()) if m in others}
            )
            if worsened:
                hidden.append(HiddenStrategy(st, f"worsens open signal on {', '.join(worsened)}"))
            else:
                shown.append(st)
        out.append(replace(s, strategies=tuple(shown), hidden_strategies=tuple(hidden)))
    return out


__all__ = ["SIGNAL_OF_METRIC", "attach_strategies"]
