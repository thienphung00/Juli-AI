"""PROTOTYPE slot filler: the small model writes ONE sentence from the frame's handed figures; the
validator checks it; one retry with the reasons; else the code's own sentence."""

from __future__ import annotations

import json
from typing import Any

from juli_backend.services.analytics_agent.frames import blocks as B
from juli_backend.services.analytics_agent.frames.validator import check
from juli_backend.services.analytics_agent.frames.voucher import Frame
from juli_backend.services.analytics_agent.types import LLMPort, Usage

SYSTEM = (
    "Bạn là Juli, trợ lý bán hàng Shopee. "
    "Viết ĐÚNG MỘT câu tiếng Việt, tối đa 30 từ, cho người bán. "
    "Chỉ dùng các con số có trong dữ liệu, viết y nguyên định dạng "
    "(dấu phẩy ngăn nghìn, dấu chấm thập phân). "
    "Không thêm số mới, không tính toán, "
    "không nhắc chỉ số hay khoảng thời gian không có trong dữ liệu. "
    "Không chào hỏi, không giải thích cách tính."
)


async def fill(frame: Frame, llm: LLMPort, question: str) -> tuple[B.Block, dict[str, Any]]:
    usages: list[Usage] = []
    rejected: list[dict[str, Any]] = []
    user = json.dumps(
        {"câu hỏi": question, "câu cần viết": frame.slot_purpose, "dữ liệu": frame.slot_facts},
        ensure_ascii=False,
    )
    sentence, source = "", "model"
    for attempt in range(2):
        text, u = await llm.text(SYSTEM, user)
        usages.append(u)
        cand = " ".join((text or "").split()).strip()
        v = check(cand, frame.rules)
        if v.ok and cand:
            sentence = cand
            break
        rejected.append({"sentence": cand, "reasons": list(v.reasons) or ["trống"]})
        user += "\nCâu trước bị từ chối: " + "; ".join(v.reasons or ("trống",)) + ". Viết lại."
    if not sentence:
        sentence, source = frame.fallback, "code"
    title = "Vì sao" if "vì sao" in frame.slot_purpose else "Vấn đề chính"
    meta = {
        "rejected": rejected,
        "source": source,
        "input_tokens": sum(u.input_tokens for u in usages),
        "output_tokens": sum(u.output_tokens for u in usages),
        "cost_usd": sum(u.cost_usd for u in usages),
    }
    return B.slot(title, sentence, source), meta


__all__ = ["SYSTEM", "fill"]
