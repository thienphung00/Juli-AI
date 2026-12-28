"""Ratchet (W4): the ``platform == "shopee"`` / ``!= "shopee"`` literals in ``backend/src``.

Each one is a place TikTok parity has to look at. The count may go down, never up, and no new
file may gain one: a new guard goes through ``api/capability_gate.py`` (the platform set is
data there, ``requires_data_on``) or ``services/capabilities`` ``can()``. When a count falls,
lower the pin here in the same change.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from eval.ratchet_base import (
    base_tree,
    judge,
    judge_mapping,
    pin_at_base,
    resolve_merge_base,
)

REPO = Path(__file__).resolve().parents[2]
THIS_FILE = "tests/unit/test_shopee_platform_literal_ratchet.py"
SRC = Path(__file__).resolve().parents[2] / "backend" / "src" / "juli_backend"
LITERAL = re.compile(r"""(?:==|!=)\s*["']shopee["']|["']shopee["']\s*(?:==|!=)""")

PINNED: dict[str, int] = {
    "api/reviewer.py": 1,
    "api/routes/ingest_connector_ticks.py": 3,
    "api/routes/ingest_fill.py": 3,  # the three principal checks (W3b), not the seller guards
    "api/routes/ingest_market.py": 1,
    "api/routes/ingest_order_ref.py": 1,
    "api/routes/shopee_analytics_common.py": 1,
    "repositories/shopee_analytics.py": 2,
    "domains/exports/services/collect.py": 3,
    "services/ops/contract_shops.py": 2,
    "services/reviewer/sandbox.py": 1,
    "services/sample_shop/seed.py": 1,
    "services/shopee_builder/ads_campaigns.py": 1,
    "services/shopee_recommendations/codes.py": 2,
    "services/shopee_recommendations/daily_generation.py": 2,
    "services/shopee_recommendations/sim_priors.py": 1,
    "services/shopee_recommendations/store.py": 1,
    "domains/stock_alert/email/job.py": 1,
}
PINNED_TOTAL = 27


def _counts(src: Path = SRC) -> Counter[str]:
    found: Counter[str] = Counter()
    for path in src.rglob("*.py"):
        n = len(LITERAL.findall(path.read_text(encoding="utf-8")))
        if n:
            found[path.relative_to(src).as_posix()] = n
    return found


def _base_counts() -> Counter[str] | None:
    """Counts on the merge-base tree (this change's own delta), None without a merge base."""
    sha = resolve_merge_base(REPO)
    tree = base_tree(REPO, sha) if sha else None
    return _counts(tree / "backend/src/juli_backend") if tree else None


def test_no_new_shopee_platform_literal() -> None:
    base = _base_counts()
    verdict = judge_mapping(
        _counts(),
        PINNED,
        None if base is None else dict(base),
        what="shopee platform literal",
        base_pinned=pin_at_base(REPO, resolve_merge_base(REPO), THIS_FILE, "PINNED"),
    )
    assert verdict.ok is True, verdict.message
    verdict.warn_hint()


def test_total_does_not_exceed_the_pin() -> None:
    base = _base_counts()
    verdict = judge(
        sum(_counts().values()),
        PINNED_TOTAL,
        None if base is None else sum(base.values()),
        what="shopee platform literal total",
        base_pinned=pin_at_base(REPO, resolve_merge_base(REPO), THIS_FILE, "PINNED_TOTAL"),
    )
    assert verdict.ok is True, verdict.message
    verdict.warn_hint()


def test_pin_sums_to_the_total() -> None:
    assert sum(PINNED.values()) == PINNED_TOTAL


def test_the_gate_holds_the_platform_set_as_data() -> None:
    gate = (SRC / "api" / "capability_gate.py").read_text(encoding="utf-8")
    assert LITERAL.search(gate) is None
