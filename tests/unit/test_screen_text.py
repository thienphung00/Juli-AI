"""Owner #126/#127: backend strings a screen renders use the new number format; the same
values written to Excel, e-mails or the Connector keep the old one."""

from __future__ import annotations

import json
import re

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from juli_backend.api.screen_text_middleware import ScreenTextMiddleware, is_screen_path
from juli_backend.services.screen_text import screen_json, screen_text
from juli_backend.services.shop_inputs.importer import _money_text

OLD = "Giá vốn ≥ giá niêm yết 15.000đ, lệch 6,0% so với AOV 83.900đ, -5.000đ, còn 8%."
NEW = "Giá vốn ≥ giá niêm yết 15,000 đ, lệch 6.0 % so với AOV 83,900 đ, −5,000 đ, còn 8 %."


def test_old_backend_text_becomes_the_screen_format() -> None:
    assert screen_text(OLD) == NEW
    assert screen_text("15000đ và 1.234.567 ₫") == "15,000 đ và 1,234,567 ₫"


def test_text_already_in_the_screen_format_is_unchanged() -> None:
    assert screen_text(NEW) == NEW
    assert screen_text("1,188,134 đ · 10.9 % · ROAS 3.99") == "1,188,134 đ · 10.9 % · ROAS 3.99"


def test_ids_dates_sizes_and_words_are_not_touched() -> None:
    for s in ("JC-2611-0007-V1", "12/11–18/11", "Nước 1.500ml", "20 đơn", "đơn 15.000", "v1.100"):
        assert screen_text(s) == s


def test_no_screen_output_has_a_glued_unit() -> None:
    out = screen_text(OLD)
    assert not re.search(r"\d[%đ₫]", out)


def test_name_and_label_fields_keep_their_text() -> None:
    body = {
        "label": "Giảm 12,5% · 3 sản phẩm",
        "product_name": "Kem 15.000đ",
        "text_vi": "giảm 12,5%",
    }
    assert screen_json(body) == {
        "label": "Giảm 12,5% · 3 sản phẩm",
        "product_name": "Kem 15.000đ",
        "text_vi": "giảm 12.5 %",
    }


def _client() -> TestClient:
    async def j(request: Request) -> Response:
        return JSONResponse({"message": OLD, "label": "Giảm 12,5%"})

    async def t(request: Request) -> Response:
        return Response(OLD, media_type="text/plain")

    routes = [
        Route(p, j)
        for p in ("/demo/x", "/ops/x", "/ingest/x", "/demo/shopee/fill-jobs", "/demo/x/export")
    ]
    routes.append(Route("/demo/text", t))
    app = Starlette(routes=routes)
    app.add_middleware(ScreenTextMiddleware)
    return TestClient(app)


@pytest.mark.parametrize("path", ["/demo/x", "/ops/x"])
def test_screen_json_answers_use_the_new_format(path: str) -> None:
    body = _client().get(path).json()
    assert body == {"message": NEW, "label": "Giảm 12,5%"}


@pytest.mark.parametrize("path", ["/ingest/x", "/demo/shopee/fill-jobs", "/demo/x/export"])
def test_connector_fill_and_export_paths_keep_the_old_format(path: str) -> None:
    assert _client().get(path).json() == {"message": OLD, "label": "Giảm 12,5%"}
    assert not is_screen_path(path)


def test_non_json_answers_are_untouched() -> None:
    r = _client().get("/demo/text")
    assert r.text == OLD


def test_content_length_matches_the_rewritten_body() -> None:
    r = _client().get("/demo/x")
    assert int(r.headers["content-length"]) == len(r.content)
    assert json.loads(r.content)["message"] == NEW


def test_the_service_value_written_elsewhere_keeps_the_old_format() -> None:
    assert _money_text(15000) == "15.000đ"
