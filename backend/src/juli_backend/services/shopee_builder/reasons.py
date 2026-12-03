"""G5 (ui-refine grill 2026-11-16): the real reason a result has no estimate, as a code plus a
short Vietnamese sentence. The UI shows "—" and the sentence on hover (Alignment 1).

Codes are stable (clients may switch on them); the sentences are the hover text. A note the
evaluators wrote for a not-estimable driver is mapped to its code by :func:`code_for_note`; the
profit reasons come from what the result itself says (:func:`profit_reason`). A card stores the
code and the sentence of its day; every read takes the sentence from the code again
(:func:`current_texts`, owner #185), so changing the table needs no recompute. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from typing import Any

from juli_backend.services.shopee_builder.engine.contract import StaleMarker

#: Batch 1201-f (F5b / F6): a result without an estimate carries the note that BLOCKS it as
#: ``notes[0]`` (the engine puts it there) and :func:`reason_of` reads it. Old data has a dated
#: sentence ("Đơn hàng đến dd/mm"): its codes are not in :data:`REASON_TEXT` (a table rewrite
#: would lose the day), the note is the text.
#: F5b: dataset of a :class:`StaleMarker` -> (code, sentence before the day)
_STALE: dict[str, tuple[str, str]] = {
    "orders": ("data_stale", "Đơn hàng đến"),
    "traffic": ("traffic_stale", "Lưu lượng đến"),
}
#: a dated code read without its note (a refused version stores the code only)
_UNDATED: dict[str, str] = {
    "data_stale": "Đơn hàng chưa đủ mới để dự báo.",
    "traffic_stale": "Lưu lượng chưa đủ mới để dự báo.",
}

#: code -> the sentence a person reads. Never says "thiếu phí hoặc giá vốn" unless that is true.
REASON_TEXT: dict[str, str] = {
    # -- no estimate at all (the result carries cost and break-even only) --
    "needs_trial_run": "Sẽ đo sau khi chạy thử.",
    "measure_after_run": "Sẽ đo sau khi chạy.",
    "kol_first_sample": "Sẽ đo sau lần gửi mẫu đầu tiên.",
    "no_keyword_data": "Chưa có dữ liệu từ khoá của sản phẩm này.",
    "no_keyword_gain": "Không thêm từ khoá nào so với hiện tại.",
    "combo_few_orders": "Chưa đủ đơn gần đây để đo số đơn lên mức combo.",
    "combo_no_history": "Shop chưa chạy combo nên chưa đo được số đơn mua thêm để lên mức combo.",
    "set_not_cheaper": "Chưa có set nào rẻ hơn mua lẻ.",
    "no_pack_evidence": "Chưa có dữ liệu bán của quy cách này.",
    "pack_already_sold": "Shop đang bán quy cách này: khách chuyển sang listing mới.",
    "followers_unknown": "Chưa biết tỉ lệ người theo dõi của shop.",
    "ads_budget_unlimited": "Chiến dịch không giới hạn ngân sách nên chưa đo được mức chi mới.",
    "ads_no_history": "Chưa có lịch sử quảng cáo ở mức này để đo.",
    "ads_no_product_rows": "Chưa có báo cáo quảng cáo theo sản phẩm để tách phần của sản phẩm.",
    "ads_no_cpa": "Chưa đo được CPA của chiến dịch hoặc sản phẩm này.",
    "ads_no_incremental": "Chưa đủ ngày có và không có quảng cáo để đo số đơn tăng thêm.",
    "ads_roas_system": "Shopee tự đặt mục tiêu ROAS nên chưa đo được mức chi mới.",
    "attach_few_orders": "Chưa đủ 10 đơn của sản phẩm chính.",
    "no_driver_data": "Chưa có dữ liệu của nguồn lưu lượng này.",
    "no_estimate": "Chưa đủ số liệu của shop để tính phương án này.",
    "low_data": "Ít dữ liệu để tính phương án này.",
    # new ads (F1 / F2 / F4) and the other blocking notes (F6)
    "ads_few_orders": "Sản phẩm chưa đủ 30 đơn trong 60 ngày.",
    "ads_no_clicks": "Sản phẩm chưa có lượt nhấp theo ngày để tính tỉ lệ chuyển đổi.",
    "ads_conversion_over_100": "Đơn nhiều hơn lượt nhấp nên chưa tính được tỉ lệ chuyển đổi.",
    "ads_spend_unknown": "Chưa biết chi phí quảng cáo hiện tại của sản phẩm.",
    "ads_no_roas_target": "Chưa có chiến dịch nào chạy ROAS mục tiêu.",
    "ads_budget_full": "Chiến dịch đang tiêu hết ngân sách nên chưa đo được phần chia lại.",
    "affiliate_no_orders": "Chưa có đơn Liên kết trong kỳ nên chưa có hoa hồng.",
    # the card's kind has no forecast (live check 30/11: these read "Chưa đủ số liệu của shop",
    # which blamed the shop's data), and a card the daily job has not computed yet
    "no_spec": "Loại đề xuất này chưa có dự báo; sẽ đo sau khi chạy.",
    "discount_not_below_current": (
        "Giá sau giảm không thấp hơn giá khách đang trả: nhập %GIẢM cao hơn mức hiện có."
    ),
    "not_computed": "Chưa tính xong; sẽ có sau lần cập nhật tới.",
    # -- profit is "—" while the rest has a figure --
    "profit_no_cost_data": (
        "Chưa tính được lợi nhuận: các đơn gần đây chưa có đủ giá vốn và phí để tính."
    ),
    "profit_cost_missing": "Chưa tính được lợi nhuận: sản phẩm chưa có giá vốn.",
    "profit_after_unknown": "Chưa tính được lợi nhuận sau thay đổi dù đã có giá vốn.",
    "profit_by_design": "Thay đổi này không tác động trực tiếp lên lợi nhuận; sẽ đo sau khi chạy.",
}

#: first matching (pattern, code) wins; patterns run on the lower-cased note
_NOTE_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p), c)
    for p, c in (
        (r"^đơn hàng đến \d", "data_stale"),
        (r"^lưu lượng đến \d", "traffic_stale"),
        (r"ít dữ liệu để đo", "low_data"),
        (r"sản phẩm chưa đủ \d+ đơn trong", "ads_few_orders"),
        (r"chưa có lượt nhấp theo ngày", "ads_no_clicks"),
        (r"đơn nhiều hơn lượt nhấp", "ads_conversion_over_100"),
        (r"chưa biết chi phí quảng cáo hiện tại", "ads_spend_unknown"),
        (r"chưa có chiến dịch nào chạy roas mục tiêu", "ads_no_roas_target"),
        (r"chỉ chia lại ngân sách", "ads_budget_full"),
        (r"chưa có đơn liên kết", "affiliate_no_orders"),
        (r"chưa đủ \d+ đơn của sản phẩm chính", "attach_few_orders"),
        (r"không thêm từ khoá", "no_keyword_gain"),
        (r"từ khoá", "no_keyword_data"),
        (r"cần chạy thử", "needs_trial_run"),
        (r"sau lần gửi mẫu", "kol_first_sample"),
        (r"đo sau khi chạy", "measure_after_run"),
        (r"chưa đủ đơn để đo số đơn lên mức combo", "combo_few_orders"),
        (r"chưa chạy combo", "combo_no_history"),
        (r"set nào rẻ hơn|phân loại nào rẻ hơn", "set_not_cheaper"),
        (r"đang bán quy cách", "pack_already_sold"),
        (r"quy cách này", "no_pack_evidence"),
        (r"người theo dõi", "followers_unknown"),
        (r"không giới hạn ngân sách", "ads_budget_unlimited"),
        (r"báo cáo quảng cáo theo sản phẩm", "ads_no_product_rows"),
        (r"chưa có lịch sử quảng cáo|chưa có lịch sử ở|chưa đo được mức chi", "ads_no_history"),
        (r"đo được cpa|chưa có chi phí và đơn", "ads_no_cpa"),
        (r"ngày có và không có quảng cáo", "ads_no_incremental"),
        (r"shopee tự đặt mục tiêu", "ads_roas_system"),
        (r"chưa có dữ liệu để đòn bẩy", "no_driver_data"),
    )
)


def code_for_note(note: str | None) -> str:
    """The reason code of a not-estimable result's note (``no_estimate`` when none matches)."""
    low = (note or "").casefold()
    for rx, code in _NOTE_RULES:
        if rx.search(low):
            return code
    return "no_estimate"


def text_for(code: str | None) -> str | None:
    """The sentence of ``code``; ``None`` for no code. An unknown code gets the general sentence."""
    if code is None:
        return None
    head = code.partition(":")[0]
    return REASON_TEXT.get(head) or _UNDATED.get(head) or REASON_TEXT["no_estimate"]


def stale_reason(marker: StaleMarker) -> dict[str, str]:
    """F5b (owner #288): old data's own code and sentence, "Đơn hàng đến dd/mm" -- the one
    wording the builder and Chat show (with ``shopee_recommendations.loader.forecast_stale``)."""
    code, lead = _STALE[marker.dataset]
    return {"reason_code": code, "reason_text": f"{lead} {marker.through:%d/%m}"}


def reason_of(notes: tuple[str, ...]) -> tuple[str, str]:
    """(code, sentence) of a result without an estimate, from ``notes[0]``, its blocking note."""
    note = notes[0] if notes else None
    code = code_for_note(note)
    if code in _UNDATED and note:
        return code, note
    return code, text_for(code) or REASON_TEXT["no_estimate"]


def profit_reason(result: Mapping[str, Any] | None, *, cost_known: bool) -> str:
    """Why an estimable result has no profit figure, from what the result itself shows."""
    if not cost_known:
        return "profit_cost_missing"
    before = ((result or {}).get("detail") or {}).get("before") or {}
    if before.get("profit") is None:
        return "profit_no_cost_data"
    return "profit_after_unknown"


def reason_fields(code: str | None) -> dict[str, str | None]:
    return {"reason_code": code, "reason_text": text_for(code)}


#: codes whose sentence carries detail that ``REASON_TEXT`` cannot (``manual.refusal`` builds it)
_DETAILED = frozenset({"discount_not_below_current"})


def current_texts(node: Any) -> None:
    """Rewrite, in place, every stored sentence under ``node`` from the ``reason_code`` saved
    beside it: ``reason_text``, and the ``message`` of a ``profit_unknown`` warning. A code this
    table does not hold (retired, or another table's) keeps its stored text; no key is added."""
    if isinstance(node, MutableMapping):
        code = node.get("reason_code")
        head = code.partition(":")[0] if isinstance(code, str) else None
        if head in _DETAILED:
            # the sentence carries the stored detail (the minimum %GIẢM): an old row keeps
            # it in the code string and is rebuilt from it, a new row keeps its stored text
            if isinstance(code, str) and ":" in code and "reason_text" in node:
                from juli_backend.services.shopee_recommendations.manual import refusal

                node["reason_text"] = refusal(code)["message"]
        elif isinstance(code, str) and code in REASON_TEXT:
            if "reason_text" in node:
                node["reason_text"] = REASON_TEXT[code]
            if node.get("type") == "profit_unknown" and "message" in node:
                node["message"] = REASON_TEXT[code]
        for value in node.values():
            current_texts(value)
    elif isinstance(node, list):
        for value in node:
            current_texts(value)
