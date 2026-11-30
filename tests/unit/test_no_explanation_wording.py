"""Owner #151 (30/11): no AI wording and no explanation lines on screen.

Scans the demo's screen code and the reviewer's backend text for the phrases the owner removed,
so they cannot come back. Test files and code comments are not screens and are skipped.
Error messages ("Chưa gửi được …") are allowed: only the phrases below are banned. The impact
provenance marker ("Số liệu minh hoạ", lib/impact-provenance.ts) is a safety guard and stays until
the owner decides.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "apps" / "demo" / "src"
BACKEND_TEXT = [ROOT / "backend" / "src" / "juli_backend" / "services" / "reviewer"]

BANNED = (
    "lưu trong Juli",
    "không gửi tới Shopee",
    "không gửi tới TikTok",
    "Với shop thật",
    "Juli soạn · bạn làm",
    "Juli soạn kịch bản",
    "bằng AI",
    "ví dụ minh hoạ",
    "là shop mẫu",
    "Chưa ước tính được",
    "chưa phải giá vốn thật",
)

_COMMENT = re.compile(r"^\s*(//|\*|/\*|#)")


def _screen_files() -> list[Path]:
    files = [p for p in DEMO.rglob("*") if p.suffix in {".ts", ".tsx"}]
    files = [p for p in files if "__tests__" not in p.parts and ".test." not in p.name]
    for base in BACKEND_TEXT:
        files += list(base.rglob("*.py"))
    return files


def _hits() -> list[str]:
    out = []
    for path in _screen_files():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _COMMENT.match(line):
                continue
            for phrase in BANNED:
                if phrase in line:
                    out.append(f"{path.relative_to(ROOT)}:{n}: {phrase}")
    return out


def test_scan_covers_the_demo_and_the_reviewer_text():
    files = _screen_files()
    assert any(p.name == "copy.ts" and "reviewer" in p.parts for p in files)
    assert any(p.name == "simulation.py" for p in files)


def test_no_banned_explanation_wording_on_screens():
    hits = _hits()
    assert hits == [], "\n".join(hits)
