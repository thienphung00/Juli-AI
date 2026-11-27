"""PROTOTYPE slot validator (owner #124 Q4 / #125): a slot sentence written by the small model is
rejected when it carries

- a number the frame's code did not hand over (every figure is code's),
- a metric the frame does not show,
- a time window other than the frame's own,
- a claim the handed figures contradict (owner #128): "lỗ / kém hiệu quả" about an entity whose
  ROAS is at or above break-even (or whose profit is >= 0), "lãi / trên hoà vốn" about one below
  it, a loss word when no handed figure is a loss, and "tăng lợi nhuận" when every handed
  Δ lợi nhuận is <= 0.

Pure; the frame passes what it rendered.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

#: a number as the model might write it: 1,188,134 / 10.9 / 3,99 / 81 / -36,644
_NUM = re.compile(r"(?<![\w/])[-−+]?\d[\d,.]*\d|(?<![\w/])\d(?![\w/])")
_DATE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")

#: metric key -> how a Vietnamese sentence names it (case-insensitive)
METRIC_WORDS: dict[str, str] = {
    "gmv": r"\bgmv\b|doanh số|doanh thu",
    "orders": r"\bđơn\b|đơn hàng",
    "aov": r"\baov\b|giá trị (trung bình )?đơn",
    "profit": r"lợi nhuận|\blãi\b|\blỗ\b|hoà vốn|hòa vốn",
    "margin": r"\bbiên\b",
    "roas": r"\broas\b",
    "cpa": r"\bcpa\b|chi phí mỗi đơn",
    "spend": r"chi phí quảng cáo|chi tiêu|ngân sách|\bchi\b",
    "voucher": r"voucher|mã giảm",
    "fee": r"(?<!chi )\bphí\b",
    "ctr": r"\bctr\b|tỷ lệ nhấp|tỉ lệ nhấp",
    "ctor": r"\bctor\b|chuyển đổi",
    "views": r"lượt xem",
    "clicks": r"lượt nhấp|\bclick",
    "units": r"sản phẩm bán ra|số lượng bán",
}

#: claim words (owner #128): a verdict the handed figures must support
NEG_CLAIM = re.compile(
    r"kém hiệu quả|không hiệu quả|chưa hiệu quả|thua lỗ|\blỗ\b"
    r"|dưới (mức )?hoà vốn|dưới (mức )?hòa vốn"
)
POS_CLAIM = re.compile(r"có lãi|\blãi\b|trên (mức )?hoà vốn|trên (mức )?hòa vốn|hiệu quả tốt")
UP_CLAIM = re.compile(
    r"tăng (lợi nhuận|lãi|chuyển đổi|doanh số|đơn)|lợi nhuận tăng|có lời|tăng hiệu quả"
)
#: a trend sentence ("giảm từ 4.52 xuống 3.51"): the pair must be a handed before -> after pair
CHANGE_CLAIM = re.compile(
    r"(giảm|tăng) từ ([-−]?\d[\d,.]*)\s*(?:đ|%| %)? (xuống|lên|còn|thành) ([-−]?\d[\d,.]*)"
)
_CLAUSE = re.compile(r"[,;.:]| nhưng | còn | trong khi | và ")

#: windows a sentence may name; the frame allows only its own
WINDOW_WORDS: tuple[str, ...] = (
    r"\b\d+\s*ngày( qua| gần nhất| trước| tới| sau)?",
    r"tuần (này|trước|qua|sau|tới)",
    r"tháng (này|trước|qua|sau|tới)",
    r"hôm (nay|qua|kia)",
    r"cuối tuần",
    r"năm (nay|ngoái)",
    r"quý (này|trước)",
)


def _value(token: str) -> float | None:
    t = token.replace("−", "-").lstrip("+-")
    if "," in t and "." in t:
        t = t.replace(",", "")  # 1,188,134.5
    elif "," in t:
        parts = t.split(",")
        # 1,188,134 (thousands) vs 3,99 (a Vietnamese decimal comma)
        t = t.replace(",", "") if all(len(p) == 3 for p in parts[1:]) else t.replace(",", ".")
    elif t.count(".") > 1:
        t = t.replace(".", "")  # 1.188.134 (Vietnamese thousands)
    try:
        return abs(float(t))
    except ValueError:
        return None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reasons: tuple[str, ...] = ()


@dataclass
class SlotRules:
    """What one frame handed over: its rendered figures, its metrics, its window phrases."""

    numbers: set[str] = field(default_factory=set)
    metrics: set[str] = field(default_factory=set)
    windows: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    #: entity name key (casefold) -> "neg" (below break-even / a loss) or "pos"
    entities: dict[str, str] = field(default_factory=dict)
    #: True when some handed figure is a loss (a negative profit, an entity "neg")
    any_loss: bool = False
    #: "neg" when every handed Δ lợi nhuận is <= 0, "pos" when one is > 0, None = none handed
    profit_direction: str | None = None
    #: (before, after) value pairs a frame shows as a change
    pairs: set[tuple[float, float]] = field(default_factory=set)

    def entity(self, name: str, verdict: str) -> None:
        """Hand one entity's verdict under its name and its name parts ("CDN/01", "Bán chạy")."""
        for part in [name, *re.split(r" - |\(|\)|·", name)]:
            key = " ".join(part.casefold().split())
            if len(key) >= 4:
                self.entities[key] = verdict
        if verdict == "neg":
            self.any_loss = True
        self.hand(name)  # a name's own digits ("15.11", "CDN/01") are not figures

    def hand(self, *rendered: str) -> None:
        for r in rendered:
            for tok in _NUM.findall(r):
                self.numbers.add(tok)
            for d in _DATE.findall(r):
                self.dates.add(d)

    def values(self) -> set[float]:
        return {v for v in (_value(t) for t in self.numbers) if v is not None}


def _close(v: float, allowed: Iterable[float]) -> bool:
    return any(abs(v - a) < 1e-6 for a in allowed)


def check(sentence: str, rules: SlotRules) -> Verdict:
    reasons: list[str] = []
    low = sentence.casefold()
    text_wo_dates = _DATE.sub(" ", sentence)
    for d in _DATE.findall(sentence):
        if d not in rules.dates:
            reasons.append(f"ngày không có trong khung: {d}")
    allowed = rules.values()
    windows_found: list[str] = []
    for pat in WINDOW_WORDS:
        for m in re.finditer(pat, low):
            windows_found.append(m.group(0).strip())
    allowed_windows = {w.casefold() for w in rules.windows}
    for w in windows_found:
        if w not in allowed_windows:
            reasons.append(f"khoảng thời gian khác khung: {w!r}")
    for tok in _NUM.findall(text_wo_dates):
        v = _value(tok)
        if v is None:
            continue
        in_window = any(tok in w for w in windows_found if w in allowed_windows)
        if not in_window and not _close(v, allowed):
            reasons.append(f"số không do code đưa: {tok}")
    for key, pat in METRIC_WORDS.items():
        if key not in rules.metrics and re.search(pat, low):
            reasons.append(f"chỉ số ngoài khung: {key}")
    reasons += _claims(low, rules)
    return Verdict(not reasons, tuple(dict.fromkeys(reasons)))


def _claims(low: str, rules: SlotRules) -> list[str]:
    out: list[str] = []
    for clause in _CLAUSE.split(low):
        ents = {v for k, v in rules.entities.items() if k in clause}
        neg, pos = NEG_CLAIM.search(clause), POS_CLAIM.search(clause)
        if neg and "pos" in ents and "neg" not in ents:
            out.append(
                f"nhận định trái số liệu: '{neg.group(0)}' về đối tượng trên hoà vốn / có lãi"
            )
        if pos and "neg" in ents and "pos" not in ents:
            out.append(f"nhận định trái số liệu: '{pos.group(0)}' về đối tượng dưới hoà vốn / lỗ")
        if neg and not ents and not rules.any_loss:
            out.append(f"nhận định trái số liệu: '{neg.group(0)}' khi không có số nào lỗ")
    for m in CHANGE_CLAIM.finditer(low):
        a, b = _value(m.group(2)), _value(m.group(4))
        if (
            a is not None
            and b is not None
            and not any(abs(a - x) < 1e-6 and abs(b - y) < 1e-6 for x, y in rules.pairs)
        ):
            out.append(f"nhận định trái số liệu: '{m.group(0)}' không phải một thay đổi khung đưa")
    up = UP_CLAIM.search(low)
    if up and rules.profit_direction == "neg":
        out.append(f"nhận định trái số liệu: '{up.group(0)}' khi mọi Δ lợi nhuận <= 0")
    return out


__all__ = [
    "METRIC_WORDS",
    "NEG_CLAIM",
    "POS_CLAIM",
    "UP_CLAIM",
    "WINDOW_WORDS",
    "SlotRules",
    "Verdict",
    "check",
]
