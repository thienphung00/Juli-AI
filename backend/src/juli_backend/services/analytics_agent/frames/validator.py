"""Slot validator (owner #124 Q4 / #125 / #128): a sentence the model wrote for a frame is
rejected when it carries

- a number the frame's code did not hand over (every figure is code's),
- a metric the frame does not show ("doanh thu" is not GMV),
- a time window or date other than the frame's own,
- a figure under another metric's name ("ROAS 3.51" when 3.51 is the break-even),
- a break-even presented as a result (a hoà vốn figure in a clause that does not say hoà vốn),
- a claim the handed figures contradict, by meaning: "lỗ / kém hiệu quả" about an entity at or
  above break-even, "lãi / trên hoà vốn" about one below it, a loss word when nothing loses,
  "tăng lợi nhuận / kéo giá trị đơn" when every handed Δ lợi nhuận is <= 0, a "từ X xuống Y"
  change that is not a handed before -> after pair,
- an internal key (snake_case, "lever"), or a campaign called "sản phẩm".

Pure: the frame hands over what it rendered. A rejected sentence is dropped; the frame stays.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

#: a number as the model might write it: 1,188,134 / 10.9 / 3,99 / 81 / -36,644
#: a lone digit may carry its unit: "0đ", "5%"
_NUM = re.compile(r"(?<![\w/])[-−+]?\d[\d,.]*\d|(?<![\w/])\d(?![\d/])(?![^\Wđ\d])")
_DATE = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
#: "09–12/11", "16/11–22/11", "12/11-15/11"
_RANGE = re.compile(r"\b(\d{1,2})(?:/(\d{1,2}))?\s*[–—-]\s*(\d{1,2})/(\d{1,2})\b")
_SNAKE = re.compile(r"\b[^\W\d_]+(?:_[^\W\d_]+)+\b")
_INTERNAL = re.compile(r"\b(lever|card_ref|draft_ref|kind|null|none)\b", re.I)

#: metric key -> how a Vietnamese sentence names it (case-insensitive)
METRIC_WORDS: dict[str, str] = {
    "gmv": r"\bgmv\b|doanh số",
    "net_revenue": r"doanh thu",
    "orders": r"\bđơn\b|đơn hàng",
    "aov": r"\baov\b|giá trị (trung bình )?(mỗi )?đơn",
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
#: the names a figure is bound to when written right before it ("ROAS 3.51")
ROLE_WORDS: dict[str, str] = {
    "break_even": r"hoà vốn|hòa vốn|break[- ]even",
    "roas": r"\broas\b",
    "gmv": r"\bgmv\b|doanh số",
    "cpa": r"\bcpa\b",
}
_BE = re.compile(ROLE_WORDS["break_even"])

NEG_CLAIM = re.compile(
    r"kém hiệu quả|không hiệu quả|chưa hiệu quả|thua lỗ|\blỗ\b"
    r"|dưới (mức )?hoà vốn|dưới (mức )?hòa vốn"
)
POS_CLAIM = re.compile(r"có lãi|\blãi\b|trên (mức )?hoà vốn|trên (mức )?hòa vốn|hiệu quả tốt")
UP_CLAIM = re.compile(
    r"tăng (lợi nhuận|lãi|chuyển đổi|doanh số|đơn|giá trị đơn)|lợi nhuận tăng|có lời"
    r"|tăng hiệu quả|kéo (giá trị đơn|doanh số|đơn|gmv|aov)|giúp (tăng|kéo)|thêm lợi nhuận"
)
CHANGE_CLAIM = re.compile(
    r"(giảm|tăng) từ ([-−]?\d[\d,.]*)\s*(?:đ|%| %)? (xuống|lên|còn|thành) ([-−]?\d[\d,.]*)"
)
_CLAUSE = re.compile(r"[,;.:]\s| nhưng | còn | trong khi | và | dù ")

WINDOW_WORDS: tuple[str, ...] = (
    r"\b\d+\s*ngày( qua| gần nhất| trước| tới| sau)?",
    r"tuần (này|trước|qua|sau|tới)",
    r"tháng (này|trước|qua|sau|tới)",
    r"hôm (nay|qua|kia)",
    r"cuối tuần",
    r"năm (nay|ngoái)",
    r"quý (này|trước)",
)


def values_of(token: str) -> set[float]:
    """Every reading of a written number: "3,99" is 3.99, "1,188" is 1188, "183.755" is either
    183.755 or 183755 (the two formats meet in one answer)."""
    t = token.replace("−", "-").lstrip("+-")
    cands: list[str] = []
    if "," in t and "." in t:
        # the last separator is the decimal one
        if t.rfind(",") > t.rfind("."):
            cands.append(t.replace(".", "").replace(",", "."))
        else:
            cands.append(t.replace(",", ""))
    elif "," in t:
        parts = t.split(",")
        if all(len(p) == 3 for p in parts[1:]):
            cands.append(t.replace(",", ""))
        if len(parts) == 2:
            cands.append(t.replace(",", "."))
    elif t.count(".") > 1:
        cands.append(t.replace(".", ""))
    elif "." in t:
        cands.append(t)
        if len(t.split(".")[1]) == 3:
            cands.append(t.replace(".", ""))
    else:
        cands.append(t)
    out: set[float] = set()
    for c in cands:
        try:
            out.add(abs(float(c)))
        except ValueError:
            continue
    return out


def _ranges(text: str) -> set[tuple[int, int, int, int]]:
    out = set()
    for m in _RANGE.finditer(text):
        d1, m1, d2, m2 = m.group(1), m.group(2), m.group(3), m.group(4)
        out.add((int(d1), int(m1 or m2), int(d2), int(m2)))
    return out


def _span(text: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """ "23/11–28/11" / "28/11" -> ((23, 11), (28, 11))."""
    rg = _ranges(text)
    if rg:
        d1, m1, d2, m2 = sorted(rg)[0]
        return (d1, m1), (d2, m2)
    ds = _DATE.findall(text)
    if ds:
        d, m = (int(x) for x in ds[0].split("/")[:2])
        return (d, m), (d, m)
    return None


def _ord(dm: tuple[int, int]) -> int:
    return dm[1] * 32 + dm[0]


def _inside(dm: tuple[int, int], span: tuple[tuple[int, int], tuple[int, int]] | None) -> bool:
    if span is None:
        return False
    a, b, x = _ord(span[0]), _ord(span[1]), _ord(dm)
    return a <= x <= b if a <= b else (x >= a or x <= b)  # a window across the new year


#: "ngày sale 15.11", "deal 11.11": a date written with a dot (a number otherwise)
_DOT_DATE = re.compile(r"(?:ngày|sale|deal|hôm)\s+(?:sale\s+)?(\d{1,2})\.(\d{1,2})\b", re.I)
#: "kỳ trước có ngày sale 15/11" -> (side, day, month)
_SIDE_SALE = re.compile(
    r"(kỳ|tuần) (trước|này|qua|vừa rồi)[^.;]{0,30}?ngày sale (\d{1,2})[/.](\d{1,2})", re.I
)
_SIDE_RANGE = re.compile(
    r"(kỳ|tuần) (trước|này|qua|vừa rồi)\s*(?:\(|từ\s+)?(\d{1,2})(?:/(\d{1,2}))?\s*[–—-]\s*"
    r"(\d{1,2})/(\d{1,2})",
    re.I,
)
#: claims that need step 4's evidence behind them
EVIDENCE_CLAIMS: dict[str, re.Pattern[str]] = {
    "under_budget": re.compile(
        r"chưa (tiêu|chi) hết ngân sách|chi dưới ngân sách|dư ngân sách|không tiêu hết", re.I
    ),
    "sale": re.compile(r"ngày sale|mega sale", re.I),
}


def _side(word: str) -> str:
    return "prev" if word.casefold() == "trước" else "cur"


def _windows_check(sentence: str, rules: SlotRules) -> list[str]:
    """#137 (12): single dates outside the frame's window, a sale day given to the wrong side,
    "tuần trước / tuần này" naming the other side's dates, a claim with no handed evidence."""
    out: list[str] = []
    spans = [s for s in (rules.cur, rules.prev) if s]
    for m in _DOT_DATE.finditer(sentence):
        dm = (int(m.group(1)), int(m.group(2)))
        if 1 <= dm[1] <= 12 and spans and not any(_inside(dm, s) for s in spans):
            out.append(f"ngày ngoài khung: {dm[0]:02d}/{dm[1]:02d}")
    if spans:
        for d in _DATE.findall(_RANGE.sub(" ", sentence)):
            dd, mm = (int(x) for x in d.split("/")[:2])
            if not any(_inside((dd, mm), s) for s in spans) and (dd, mm) not in rules.sale_days:
                out.append(f"ngày ngoài khung: {dd:02d}/{mm:02d}")
    for m in _SIDE_SALE.finditer(sentence):
        side, dm = _side(m.group(2)), (int(m.group(3)), int(m.group(4)))
        span = rules.prev if side == "prev" else rules.cur
        if not _inside(dm, span) or dm not in rules.sale_days:
            where = f"{m.group(1)} {m.group(2)}".casefold()
            out.append(f"ngày sale {dm[0]:02d}/{dm[1]:02d} không thuộc {where}")
    for m in _SIDE_RANGE.finditer(sentence):
        side = _side(m.group(2))
        a = (int(m.group(3)), int(m.group(4) or m.group(6)))
        b = (int(m.group(5)), int(m.group(6)))
        other = rules.cur if side == "prev" else rules.prev
        own = rules.prev if side == "prev" else rules.cur
        if other is not None and (a, b) == other and (a, b) != own:
            out.append(f"nhãn kỳ sai: '{m.group(1)} {m.group(2)}' cho {a[0]:02d}/{a[1]:02d}–"
                       f"{b[0]:02d}/{b[1]:02d}")  # fmt: skip
    for need, pat in EVIDENCE_CLAIMS.items():
        hit = pat.search(sentence)
        if hit and need not in rules.evidence:
            out.append(f"nhận định không có số liệu đi kèm: {hit.group(0)}")
    return out


def _key(s: str) -> str:
    return " ".join(s.casefold().split())


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reasons: tuple[str, ...] = ()


@dataclass
class SlotRules:
    """What one frame handed over: its rendered figures (with their roles), metrics, windows."""

    numbers: set[str] = field(default_factory=set)
    metrics: set[str] = field(default_factory=set)
    windows: set[str] = field(default_factory=set)
    dates: set[str] = field(default_factory=set)
    ranges: set[tuple[int, int, int, int]] = field(default_factory=set)
    #: value -> the roles it was handed under ("roas", "break_even", "gmv" ...)
    roles: dict[float, set[str]] = field(default_factory=dict)
    #: entity name key (casefold) -> "neg" (below break-even / a loss) or "pos"
    entities: dict[str, str] = field(default_factory=dict)
    #: campaign name keys: never called "sản phẩm"
    campaigns: set[str] = field(default_factory=set)
    any_loss: bool = False
    #: "neg" when every handed Δ lợi nhuận is <= 0, "pos" when one is > 0, None = none handed
    profit_direction: str | None = None
    pairs: set[tuple[float, float]] = field(default_factory=set)
    #: #137 (12): the frame's current / compared window as (day, month) bounds
    cur: tuple[tuple[int, int], tuple[int, int]] | None = None
    prev: tuple[tuple[int, int], tuple[int, int]] | None = None
    #: the sale days on screen, (day, month)
    sale_days: set[tuple[int, int]] = field(default_factory=set)
    #: what step 4 handed evidence for ("under_budget", "sale")
    evidence: set[str] = field(default_factory=set)

    def sale(self, note: str) -> None:
        """The sale-day note on screen ("Ngày sale: 25/11"): its days are evidence."""
        for d in _DATE.findall(note):
            dd, mm = d.split("/")[:2]
            self.sale_days.add((int(dd), int(mm)))
            self.dates.add(d)
        if self.sale_days:
            self.evidence.add("sale")

    def entity(self, name: str, verdict: str | None, *, campaign: bool = False) -> None:
        """Hand one entity's verdict under its name and its name parts ("CDN/01", "Bán chạy")."""
        for part in [name, *re.split(r" - |\(|\)|·", name)]:
            key = _key(part)
            if len(key) >= 4:
                if verdict:
                    self.entities[key] = verdict
                if campaign:
                    self.campaigns.add(key)
        if verdict == "neg":
            self.any_loss = True
        self.hand(name)  # a name's own digits ("15.11", "CDN/01") are not figures

    def window(self, label: str) -> None:
        """The frame's own window: its phrase, its dates and ranges (and its two sides)."""
        self.windows.add(_key(label))
        self.hand(label)
        cur, _, prev = label.partition(" so với ")
        spans = [_span(cur), _span(prev) if prev else None]
        if spans[0] and self.cur is None:
            self.cur = spans[0]
        if spans[1] and self.prev is None:
            self.prev = spans[1]

    def hand(self, *rendered: str) -> None:
        for r in rendered:
            self.ranges |= _ranges(r)
            for d in _DATE.findall(r):
                self.dates.add(d)
            for tok in _NUM.findall(_DATE.sub(" ", _RANGE.sub(" ", r))):
                self.numbers.add(tok)

    def figure(self, rendered: str, role: str) -> None:
        """A figure handed under its role: "ROAS 3.51" must be a roas, not the break-even."""
        self.hand(rendered)
        for tok in _NUM.findall(rendered):
            for v in values_of(tok):
                self.roles.setdefault(v, set()).add(role)

    def values(self) -> set[float]:
        return {v for t in self.numbers for v in values_of(t)}


def _close(vs: Iterable[float], allowed: Iterable[float]) -> bool:
    al = list(allowed)
    return any(abs(v - a) < 1e-6 for v in vs for a in al)


def _roles(vs: set[float], rules: SlotRules) -> set[str]:
    out: set[str] = set()
    for v in vs:
        for a, rs in rules.roles.items():
            if abs(v - a) < 1e-6:
                out |= rs
    return out


def check(sentence: str, rules: SlotRules) -> Verdict:
    reasons: list[str] = []
    low = sentence.casefold()
    for m in _SNAKE.finditer(sentence):
        reasons.append(f"khoá nội bộ: {m.group(0)}")
    for m in _INTERNAL.finditer(sentence):
        reasons.append(f"từ nội bộ: {m.group(0)}")
    for k in rules.campaigns:
        if re.search(r"sản phẩm\W{0,3}" + re.escape(k), low):
            reasons.append(f"chiến dịch gọi là sản phẩm: {k}")
    for rg in _ranges(sentence):
        if rg not in rules.ranges:
            reasons.append(
                f"khoảng ngày khác khung: {rg[0]:02d}/{rg[1]:02d}–{rg[2]:02d}/{rg[3]:02d}"
            )
    no_ranges = _RANGE.sub(" ", sentence)
    for d in _DATE.findall(no_ranges):
        if d not in rules.dates:
            reasons.append(f"ngày không có trong khung: {d}")
    windows_found = [m.group(0).strip() for pat in WINDOW_WORDS for m in re.finditer(pat, low)]
    allowed_windows = rules.windows
    for w in windows_found:
        if not any(w in a for a in allowed_windows):
            reasons.append(f"khoảng thời gian khác khung: {w!r}")
    allowed = rules.values()
    text = _DATE.sub(" ", no_ranges)
    for clause in _CLAUSE.split(text):
        cl = clause.casefold()
        for m in _NUM.finditer(clause):
            tok = m.group(0)
            vs = values_of(tok)
            if not vs:
                continue
            if any(tok in w for w in windows_found):
                continue
            if not _close(vs, allowed):
                reasons.append(f"số không do code đưa: {tok}")
                continue
            roles = _roles(vs, rules)
            if not roles:
                continue
            # the role word written right before the figure ("ROAS 3.51", "hoà vốn 3.15")
            before = cl[max(0, m.start() - 28) : m.start()]
            last: tuple[int, str] | None = None
            for role, pat in ROLE_WORDS.items():
                for hit in re.finditer(pat, before):
                    if last is None or hit.start() >= last[0]:
                        last = (hit.start(), role)
            if last is not None and last[1] not in roles:
                reasons.append(f"số {tok} không phải {last[1]}")
            elif roles == {"break_even"} and not _BE.search(cl):
                reasons.append(f"hoà vốn {tok} trình bày như kết quả")
    for key, pat in METRIC_WORDS.items():
        if key not in rules.metrics and re.search(pat, low):
            reasons.append(f"chỉ số ngoài khung: {key}")
    reasons += _claims(low, rules)
    reasons += _windows_check(sentence, rules)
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
        a, b = values_of(m.group(2)), values_of(m.group(4))
        if not any(
            abs(x - pa) < 1e-6 and abs(y - pb) < 1e-6
            for x in a
            for y in b
            for pa, pb in rules.pairs
        ):
            out.append(f"nhận định trái số liệu: '{m.group(0)}' không phải một thay đổi khung đưa")
    up = UP_CLAIM.search(low)
    if up and rules.profit_direction == "neg":
        out.append(f"nhận định trái số liệu: '{up.group(0)}' khi mọi Δ lợi nhuận <= 0")
    return out


def split_sentences(text: str) -> list[str]:
    """A written text -> its sentences (a number's '.' / ',' never splits)."""
    parts = re.split(r"(?<=[.!?])\s+(?=[^\d\s])|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def orphan_leadins(units: list[tuple[str, bool, bool]]) -> set[int]:
    """The kept lead-ins ("…:") whose content was dropped. `units`: a text's sentences in order
    as (sentence, kept, is a list item). A lead-in before a list keeps its place while one item
    of that list is kept; before prose, while the next sentence is kept. At the end of a text it
    introduces nothing. Read backwards, so a lead-in of a dropped lead-in goes too."""
    kept = [ok for _, ok, _ in units]
    out: set[int] = set()
    for i in range(len(units) - 1, -1, -1):
        sentence, _, _ = units[i]
        if not kept[i] or not sentence.rstrip().endswith(":"):
            continue
        end = i + 1
        while end < len(units) and units[end][2]:
            end += 1
        content = range(i + 1, end) if end > i + 1 else range(i + 1, min(i + 2, len(units)))
        if not any(kept[j] for j in content):
            kept[i] = False
            out.add(i)
    return out


__all__ = [
    "METRIC_WORDS",
    "NEG_CLAIM",
    "POS_CLAIM",
    "ROLE_WORDS",
    "UP_CLAIM",
    "WINDOW_WORDS",
    "SlotRules",
    "Verdict",
    "check",
    "orphan_leadins",
    "split_sentences",
    "values_of",
]
