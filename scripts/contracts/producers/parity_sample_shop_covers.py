"""Parity producer: the cover image URLs the sample shop's catalog posts.

Each URL is served from the web app's public folder (same origin, no outbound fetch); a vitest file
in the demo app checks that every one of these files exists there (split Phase 2, a3).
"""

from __future__ import annotations

from datetime import date

OUTPUT = "parity/sample_shop_covers.json"


def build() -> dict | list:
    from scripts.sample_shop.generator import generate

    sample = generate(date(2026, 11, 10))
    urls = {
        row["image"]
        for post in sample.posts
        if post.dataset == "item_snapshot"
        for row in post.body["rows"]
        if row.get("image")
    }
    return sorted(urls)
