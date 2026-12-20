"""The partner reviewer gate, shop pin and response mask (fast track P32-A, D42).

Contract ``fasttrack/contracts/p32-reviewer-access.md`` §2-§3. Three pieces:

- :func:`reviewer_gate` -- bound into ``core.security.get_current_user`` by
  :func:`install`. Runs for every reviewer token before the ``users`` read and
  before any route code: account state (expired / revoked / unknown → 403),
  then the **allowlist** of ``(method, route template)`` (anything else → 403,
  audited), then the once-per-session sign-in audit. It leaves a
  :class:`ReviewerContext` on ``request.state``.
- :func:`enter_reviewer_shop` -- what ``get_active_shop`` does for a reviewer:
  only the alias id is accepted in ``X-Shop-Id``; the pinned shop
  (``REVIEWER_SHOP_ID``) is entered through the ops view-as machinery. With
  no pin (D42 amendment, 2026-10-15: the reviewer uses the demo's sample shop,
  which needs no API) the reviewer has no shop at all: 403 ``shop``.
  P74-A (D77): ``REVIEWER_SHOP_IDS`` pins several shops (default first). The gate
  selects ONE per request from ``X-Shop-Id`` (``config.select_pin``; no header: the
  default) and everything after -- the identity load and its caches, the pin's
  classification, the mask dictionary, the sandbox-only refusals, the simulation --
  follows that selected pin alone. A masked pin still takes its alias only.
- :class:`ReviewerMaskMiddleware` -- masks every JSON body of a reviewer
  request (D25.6 / ADR-038 §8); a non-JSON body becomes 502 (fail closed).

The guarantee that a reviewer never writes a real shop: a masked pin gets only
:data:`ALLOWED_ENDPOINTS` (reads, the audit-only simulation, and routes its shop
entry refuses), whatever the UI shows. batch-1201 (owner #177 / #180): on a LIVE pin
(Juli's writable sandbox or the sample shop) a reviewer also gets every other seller
route in :data:`LIVE_PIN_ROUTES`; :data:`CLOSED_ROUTES` and :data:`HELD_ROUTES` are
refused on every pin. A new seller route is refused until it is on one of these lists
(``tests/unit/test_reviewer_seller_routes.py``). Work such a request queues keeps the
reviewer mark in the worker (``services/reviewer/worker_mark``).

Fast track P64 (D73): a pin to Juli's own TikTok Shop SANDBOX shop is the "live
sandbox" mode (``services/reviewer/sandbox.classify_pin``): no identity mask, and
more allowlisted routes -- only there: ``/v1/reviewer/shop`` (connection + synced
at), ``/v1/reviewer/shop/sync`` and (D73.4) the seller's own agent-run routes
(:data:`SANDBOX_RUN_ENDPOINTS`, with "Hoàn tác" since P70), plus the shop's rule
writes ("Đặt ngưỡng" / "Sửa quy tắc", :data:`SANDBOX_RULE_ENDPOINTS`) on that shop's
own Juli rows. Duyệt starts the same agent run a seller's approve starts, streamed
over the same SSE route; its writes reach TikTok only through the sandbox shop's
``SandboxWriteClientFactory`` (``services/agent/composition``). The run and rule
routes refuse (403 ``sandbox_only``) on a masked pin; since batch-1201 the sample pin
takes them too, writing Juli rows only. ``/v1/reviewer/shop(/sync)`` stay the
sandbox's. The simulation refuses (403 ``sandbox_live``) on the sandbox pin. Every
reviewer request is marked (``integrations.tiktok.mark_reviewer_session``) so the
production write resolver and factory refuse it whatever route it reaches.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from juli_backend.core.security import (
    REVIEWER_DENIED_HEADER,
    REVIEWER_USER_STATE_KEY,
    VerifiedToken,
    bind_reviewer_gate,
)
from juli_backend.database import Shop, set_tenant_context
from juli_backend.database.tenant_context import _apply_tenant_context_to_session
from juli_backend.integrations.tiktok import mark_reviewer_session
from juli_backend.models.models import ActionCardApproval
from juli_backend.services import reviewer as reviewer_service
from juli_backend.services.agent_runs import RunViewer
from juli_backend.services.ops import audit
from juli_backend.services.reviewer import MaskDictionary, PinMode, ReviewerAccount

logger = logging.getLogger(__name__)

#: ``request.state`` attribute (and ``scope["state"]`` key) of a reviewer request.
STATE_KEY = "juli_reviewer"

_GET = "GET"
_R = "juli_backend.api.routes."
_DOMAIN_ROUTE_MODULE = re.compile(r"juli_backend\.domains\.\w+\.api\.(\w+)")
#: P64 (D73.4): the seller's own agent-run routes, for a reviewer ONLY on a writable
#: sandbox pin (``enter_reviewer_shop`` refuses them, 403 ``sandbox_only``, on any other
#: pin). Duyệt starts the same run a seller's approve starts; the run streams over the
#: same SSE route and waits for the same confirmation. Seller Center "applied" stays off
#: the list (read-only); the rules are :data:`SANDBOX_RULE_ENDPOINTS`.
#:
#: P70 (owner, 2026-10-28): "Hoàn tác" joins the list. A revert starts a NEW run that
#: stops at the same confirmation before any TikTok write (``RevertPlanner`` + the CONFIRM
#: pause), and that write goes through the same sandbox write leg as Duyệt's
#: (``workers/tasks/agent_workflow._write_resources_for_leg``) -- same safety as Duyệt. The
#: route itself refuses a run the reviewer did not start (P66, ``reviewer_started_run``).
#: The day-7 "Giữ thay đổi" (``dismiss_revert_question``) stays off: the sandbox shop has
#: no measurement, so the panel never asks it.
SANDBOX_RUN_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", _R + "demo_execution:approve_demo_decision"),  # /v1/demo/decisions/{id}/approve
        (_GET, _R + "agent_runs:stream_run_events"),  # /v1/demo/runs/{run_id}/events
        ("POST", _R + "agent_runs:submit_confirmation_decision"),  # …/confirmations/{id}
        ("POST", _R + "agent_runs:cancel_run"),  # /v1/demo/runs/{run_id}/cancel
        ("POST", _R + "demo_run_flows:submit_run_photo"),  # /v1/demo/runs/{run_id}/photo
        ("POST", _R + "demo_run_changes:decline_run"),  # /v1/demo/runs/{run_id}/decline
        ("POST", _R + "demo_run_changes:start_run_revert"),  # /v1/demo/runs/{run_id}/revert
    }
)
#: P64 (D73.4, integration): the seller's own rule writes -- "Đặt ngưỡng" (the stability
#: bands) and "Sửa quy tắc" -- for a reviewer ONLY on a writable sandbox pin, exactly like
#: :data:`SANDBOX_RUN_ENDPOINTS` (403 ``sandbox_only`` + refusal audit on any other pin). They
#: write Juli's own ``shop_rules`` rows for the pinned sandbox shop (its tenant scope); nothing
#: reaches TikTok. Without them a reviewer can never set the bands Duyệt waits for.
SANDBOX_RULE_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("PUT", _R + "demo_rules:put_shop_rule"),  # /v1/demo/rules/{rule_key}
        ("DELETE", _R + "demo_rules:delete_shop_rule"),  # /v1/demo/rules/{rule_key}
    }
)
#: The seller run and rule routes of the every-pin list that the shop entry takes only on a
#: LIVE pin: Juli's writable sandbox and, since batch-1201 (#177), the sample shop (Juli rows
#: only). Any other pin: 403 ``sandbox_only``.
SANDBOX_ONLY_ENDPOINTS: frozenset[tuple[str, str]] = SANDBOX_RUN_ENDPOINTS | SANDBOX_RULE_ENDPOINTS

#: batch-1201 (owner #159 Q5, #160, #177): "a reviewer on the TikTok sandbox and the Shopee
#: sample shop can do everything a real seller can". The seller routes, beyond the every-pin
#: list, that a reviewer reaches ONLY on a LIVE pin -- Juli's writable sandbox or the sample
#: shop (the gate checks the pin it loaded; the shop entry checks it again). On a masked pin, or
#: with no pin, each is 403 ``read_only``.
#:
#: Each entry is ``(method, endpoint) -> (kind, screen)``. ``read`` writes nothing; ``write`` is
#: the seller's own write, audited on the sample pin (``reviewer_sample_write``: route, shop; no
#: PII). What keeps a write off real shops is below the route: the sandbox leg for the sandbox
#: shop, and for the sample shop Juli rows only -- no Connector fill job (the queue is off in a
#: reviewer session) and no platform client in the request or in the worker
#: (``services/execution.refuse_reviewer_off_sandbox``). A Shopee-only route still answers 409
#: on the TikTok sandbox, as it does the sandbox's seller.
LIVE_PIN_ROUTES: dict[tuple[str, str], tuple[Literal["read", "write"], str]] = {
    # -- Tổng quan / Phân tích / Sản phẩm
    (_GET, _R + "demo_shopee_analytics:shopee_export_tong_quan"): ("read", "Tổng quan: Excel"),
    (_GET, _R + "demo_shopee_analytics:shopee_export_ke_hoach"): ("read", "Kế hoạch: Excel"),
    (_GET, _R + "demo_shopee_analytics:shopee_kols_compare"): ("read", "Phân tích: so sánh KOL"),
    (_GET, _R + "demo_shopee_market:product_market_price"): (
        "read",
        "Sản phẩm: giá thị trường (stored)",
    ),
    (_GET, _R + "demo_shopee_pages:seller_keywords"): ("write", "Từ khóa (the GET commits)"),
    (_GET, _R + "demo_shopee_pages:seller_products"): ("read", "Sản phẩm"),
    (_GET, _R + "demo_shopee_pages:seller_flows"): ("read", "Luồng"),
    (_GET, _R + "demo_shopee_pages:seller_ads"): ("read", "Quảng cáo"),
    (_GET, _R + "demo_shopee_pages:seller_promotions"): ("read", "Khuyến mãi"),
    (_GET, _R + "demo_shopee_pages:seller_orders"): ("read", "Đơn hàng"),
    (_GET, _R + "demo_stock_alert:stock_list"): ("read", "Sản phẩm: tồn kho"),
    ("PUT", _R + "demo_stock_alert:set_tracking"): ("write", "Sản phẩm: Theo dõi"),
    (_GET, _R + "products:list_products"): ("read", "Sản phẩm"),
    (_GET, _R + "orders:list_orders"): ("read", "Đơn hàng"),
    ("POST", _R + "orders:confirm_shipment"): ("write", "Đơn hàng: xác nhận giao (Juli row)"),
    (_GET, _R + "creators:list_creators"): ("read", "Nhà sáng tạo"),
    (_GET, _R + "creators:get_creator_content"): ("read", "Nhà sáng tạo: nội dung"),
    (_GET, _R + "tiktok_sync_status:get_current_shop_sync_status"): ("read", "Đồng bộ: trạng thái"),
    (_GET, _R + "connector_fill_flag:demo_connector_fill"): ("read", "Connector: cờ điền form"),
    (_GET, _R + "ingest_fill:seller_fill_jobs"): (
        "write",
        "Thực hiện: việc điền form (the GET commits)",
    ),
    ("POST", _R + "ingest_fill:seller_cancel_fill_job"): ("write", "Thực hiện: huỷ việc điền form"),
    # -- Thông số shop và kế hoạch thay đổi
    (_GET, _R + "demo_shop_inputs:get_shop_inputs"): ("read", "Thông số shop"),
    (_GET, _R + "demo_shop_inputs:download_template"): ("read", "Thông số shop: tệp mẫu"),
    ("POST", _R + "demo_shop_inputs:preview_shop_inputs"): ("read", "Thông số shop: xem trước"),
    ("POST", _R + "demo_shop_inputs:apply_shop_inputs"): ("write", "Thông số shop: áp dụng"),
    (_GET, _R + "demo_shop_inputs:get_versions"): ("read", "Thông số shop: lịch sử"),
    ("POST", _R + "demo_shop_inputs:restore_shop_input"): ("write", "Thông số shop: khôi phục"),
    (_GET, _R + "demo_planned_changes:get_overview"): ("read", "Thay đổi đã lên kế hoạch"),
    (_GET, _R + "demo_planned_changes:download_template"): ("read", "Thay đổi: tệp mẫu"),
    ("POST", _R + "demo_planned_changes:preview"): ("read", "Thay đổi: xem trước"),
    ("POST", _R + "demo_planned_changes:apply"): ("write", "Thay đổi: áp dụng"),
    (_GET, _R + "demo_planned_changes:list_versions"): ("read", "Thay đổi: lịch sử"),
    (_GET, _R + "demo_planned_changes:get_version"): ("read", "Thay đổi: một phiên bản"),
    # -- Quyết định · Thực hiện · Đo lường (Shopee)
    (_GET, _R + "demo_shopee_recommendations:list_recommendations"): ("read", "Quyết định"),
    (_GET, _R + "demo_shopee_recommendations:recommendation_detail"): ("read", "Quyết định"),
    ("POST", _R + "demo_shopee_recommendations:approve_recommendation"): ("write", "Duyệt"),
    ("POST", _R + "demo_shopee_recommendations:recommendation_whatif"): ("write", "what-if"),
    ("POST", _R + "demo_shopee_recommendations:request_change"): ("write", "Yêu cầu chỉnh"),
    ("POST", _R + "demo_shopee_recommendations:dismiss_recommendation"): ("write", "Bỏ qua"),
    ("POST", _R + "demo_shopee_recommendations:recommendation_executed"): ("write", "Đã làm"),
    ("POST", _R + "demo_shopee_recommendations:recommendation_reverted"): ("write", "Đã hoàn tác"),
    ("POST", _R + "demo_shopee_reco_manual:compare_variants"): ("read", "Tự tạo: compare"),
    ("POST", _R + "demo_shopee_reco_manual:create_manual_card"): ("write", "Tự tạo: Chọn"),
    (_GET, _R + "demo_shopee_reco_plan:get_plan"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:get_aggregate"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:get_plan_stock"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:list_plans"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:plan_by_code"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:get_plan_by_id"): ("read", "Kế hoạch"),
    (_GET, _R + "demo_shopee_reco_plan:export_plan"): ("read", "Kế hoạch: Excel"),
    (_GET, _R + "demo_shopee_reco_plan:list_change_sets"): ("read", "Đo lường"),
    ("POST", _R + "demo_shopee_reco_plan:add_card"): ("write", "Kế hoạch"),
    ("POST", _R + "demo_shopee_reco_plan:refresh_base"): ("write", "Kế hoạch: Cập nhật số"),
    ("POST", _R + "demo_shopee_reco_plan:remove_card"): ("write", "Kế hoạch"),
    ("POST", _R + "demo_shopee_reco_plan:move_card"): ("write", "Kế hoạch"),
    ("POST", _R + "demo_shopee_reco_plan:switch_version"): ("write", "Kế hoạch"),
    ("POST", _R + "demo_shopee_reco_plan:plan_whatif"): ("write", "Kế hoạch: what-if"),
    ("POST", _R + "demo_shopee_reco_plan:create_group"): ("write", "Kế hoạch: Nhóm"),
    ("POST", _R + "demo_shopee_reco_plan:group_period"): ("write", "Kế hoạch: Nhóm"),
    ("POST", _R + "demo_shopee_reco_plan:group_remove_member"): ("write", "Kế hoạch: Nhóm"),
    ("POST", _R + "demo_shopee_reco_plan:group_cancel"): ("write", "Kế hoạch: Nhóm"),
    ("POST", _R + "demo_shopee_reco_plan:confirm_plan"): ("write", "Kế hoạch: Xác nhận"),
    ("POST", _R + "demo_shopee_reco_plan:plan_window"): ("write", "Đo lường: cửa sổ"),
    ("POST", _R + "demo_shopee_reco_plan:change_set_window"): ("write", "Đo lường: cửa sổ"),
    (_GET, _R + "demo_shopee_reco_execution:get_execution"): ("read", "Thực hiện"),
    # batch-1201 s4 (owner #50): board reset and imported cards; ``board_reset.require_owner``
    # admits the reviewer whose pin is the sample shop (Juli rows only; Shopee-only: 409 on
    # the TikTok sandbox).
    ("POST", _R + "demo_shopee_board:reset_board"): ("write", "Thực hiện: đặt lại bảng"),
    ("POST", _R + "demo_shopee_board:preview_external"): ("read", "Thực hiện: nhập thẻ, xem trước"),
    ("POST", _R + "demo_shopee_board:commit_external"): ("write", "Thực hiện: nhập thẻ"),
    (_GET, _R + "demo_shopee_board:external_import_status"): (
        "read",
        "Thực hiện: nhập thẻ, trạng thái",
    ),
    (_GET, _R + "demo_shopee_reco_execution:get_measurements"): ("read", "Đo lường"),
    # -- Tự tạo (AI drafts are capped: one per product per type, #181)
    (_GET, _R + "demo_shopee_builder:builder_products"): ("read", "Tự tạo"),
    (_GET, _R + "demo_shopee_builder:builder_variations"): ("read", "Tự tạo"),
    (_GET, _R + "demo_shopee_builder:builder_keywords"): ("read", "Tự tạo › Tiêu đề"),
    (_GET, _R + "demo_shopee_builder:builder_co_purchase"): ("read", "Tự tạo › Deal Sốc"),
    (_GET, _R + "demo_shopee_builder:builder_campaigns"): ("read", "Tự tạo › Dịch vụ hiển thị"),
    (_GET, _R + "demo_shopee_market:builder_market_range"): ("read", "Tự tạo › giá thị trường"),
    (_GET, _R + "demo_shopee_builder:builder_banner"): ("read", "Tự tạo › Ảnh bìa"),
    (_GET, _R + "demo_shopee_builder:list_exclusions"): ("read", "Loại trừ"),
    ("POST", _R + "demo_shopee_builder_p98:ads_setup"): ("read", "Tự tạo › Dịch vụ hiển thị"),
    ("POST", _R + "demo_shopee_builder_p98:combo_options"): ("read", "Tự tạo › Combo"),
    ("POST", _R + "demo_shopee_builder_p98:kol_setup"): ("read", "Tự tạo › KOL"),
    ("POST", _R + "demo_shopee_builder:builder_evaluate"): ("read", "Tự tạo"),
    ("POST", _R + "demo_shopee_builder:builder_compare"): ("read", "Tự tạo"),
    ("POST", _R + "demo_shopee_builder:builder_choose"): ("write", "Tự tạo: Chọn"),
    ("POST", _R + "demo_shopee_builder:builder_group"): ("write", "Tự tạo: Chạy cùng nhau"),
    ("POST", _R + "demo_shopee_builder:builder_title_drafts"): ("write", "Tự tạo › Tiêu đề: viết"),
    ("POST", _R + "demo_shopee_builder:builder_cover_drafts"): ("write", "Tự tạo › Ảnh bìa: viết"),
    ("POST", _R + "demo_shopee_builder:builder_description_drafts"): (
        "write",
        "Tự tạo › Mô tả: viết",
    ),
    ("POST", _R + "demo_shopee_builder:builder_banner_save"): ("write", "Ảnh bìa: lưu banner"),
    # batch-1204 T6: the cost editor -- classified like the shop-inputs routes (the cost is a shop
    # input): reads and the preview are reads, save / clear follow ``apply_shop_inputs`` (write)
    (_GET, _R + "demo_shopee_builder:builder_cost_rows"): ("read", "Thông số shop: giá vốn"),
    ("POST", _R + "demo_shopee_builder:builder_cost_preview"): (
        "read",
        "Thông số shop: giá vốn, xem trước",
    ),
    ("PUT", _R + "demo_shopee_builder:builder_cost_save"): ("write", "Thông số shop: giá vốn"),
    ("DELETE", _R + "demo_shopee_builder:builder_cost_clear"): (
        "write",
        "Thông số shop: xoá giá vốn",
    ),
    ("PUT", _R + "demo_shopee_builder:add_exclusion"): ("write", "Loại trừ"),
    ("DELETE", _R + "demo_shopee_builder:undo_exclusion"): ("write", "Loại trừ: hoàn tác"),
    # -- Thẻ, lượt chạy và nội dung
    (_GET, _R + "recommendations:list_recommendations"): (
        "write",
        "Gợi ý (the first GET stores them)",
    ),
    (_GET, _R + "action_cards:list_action_cards"): ("read", "Thẻ"),
    (_GET, _R + "action_cards:get_action_card_inputs"): ("read", "Thẻ: thông số"),
    ("POST", _R + "action_cards:refresh_action_cards"): ("write", "Thẻ: làm mới (queued)"),
    ("POST", _R + "executions:enqueue_execution"): ("write", "Thực hiện (queued)"),
    (_GET, _R + "executions:get_execution_status"): ("read", "Thực hiện: trạng thái"),
    ("POST", _R + "outcomes:record_outcome"): ("write", "Kết quả"),
    (_GET, _R + "workflow_outcomes:get_workflow_outcome_metrics"): ("read", "Kết quả"),
    ("POST", _R + "demo_execution:reject_demo_decision"): ("write", "Từ chối"),
    ("POST", _R + "demo_run_changes:dismiss_revert_question"): ("write", "Giữ thay đổi"),
    ("POST", _R + "demo_run_flows:mark_run_applied"): ("write", "Đã áp dụng (queued)"),
    ("POST", _R + "demo_content_runs:use_content_script"): (
        "write",
        "Nội dung: dùng kịch bản (queued)",
    ),
    ("POST", _R + "demo_content_runs:redraft_content_script"): (
        "write",
        "Nội dung: soạn lại (capped)",
    ),
    ("POST", _R + "demo_content_runs:mark_content_published"): (
        "write",
        "Nội dung: đã đăng (queued)",
    ),
    ("POST", _R + "demo_content_analysis:create_content_upload"): (
        "write",
        "Nội dung: tải lên (capped)",
    ),
    ("PUT", _R + "demo_content_analysis:upload_content_chunk"): (
        "write",
        "Nội dung: tải lên (capped)",
    ),
}
#: Every route of :data:`LIVE_PIN_ROUTES` (reads and writes).
LIVE_PIN_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(LIVE_PIN_ROUTES)
#: Its writes.
LIVE_PIN_WRITE_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    key for key, (kind, _) in LIVE_PIN_ROUTES.items() if kind == "write"
)

#: The owner's closed list (#180): refused to a reviewer on every pin (403 ``read_only``,
#: audited), with every Juli Ops route. Documentation and a test pin -- a route on no admitting
#: list is refused all the same.
CLOSED_ROUTES: dict[tuple[str, str], str] = {
    (_GET, _R + "auth_tiktok:tiktok_oauth_start"): "connect a TikTok shop",
    (_GET, _R + "auth_tiktok_business_account_holder:tiktok_business_account_holder_start"): (
        "connect a TikTok Business account holder"
    ),
    (_GET, _R + "auth_tiktok_business_advertiser:tiktok_business_advertiser_oauth_start"): (
        "connect a TikTok Business advertiser"
    ),
    ("POST", _R + "shops:create_shopee_shop"): "connect a Shopee shop",
    (_GET, _R + "auth_shopee:shopee_oauth_start"): "connect a Shopee app (Open API)",
    (_GET, _R + "auth_shopee:shopee_cancel_start"): "cancel a Shopee app authorization",
    ("POST", _R + "auth_shopee:shopee_disconnect"): "disconnect a Shopee app",
    ("PATCH", _R + "me:patch_privacy"): "privacy change",
    ("POST", _R + "me:post_consent"): "consent change",
    ("POST", _R + "me:request_deletion"): "account deletion",
    ("DELETE", _R + "me:cancel_deletion"): "account deletion",
    ("POST", _R + "shop_invites:preview_shop_invite"): "accepting a shop invite",
    ("POST", _R + "shop_invites:accept_shop_invite"): "accepting a shop invite",
    ("POST", _R + "businesses:create_business_invite"): "business invite",
    ("DELETE", _R + "businesses:remove_business_member"): "business member removal",
    ("POST", _R + "ingest:create_pairing_code"): "Connector pairing code",
    (_GET, _R + "ingest:list_ingest_tokens"): "Connector tokens",
    ("POST", _R + "ingest:revoke_inactive_ingest_tokens"): "Connector token revoke",
    ("DELETE", _R + "ingest:revoke_ingest_token"): "Connector token revoke (disconnect)",
    # batch-1201 s4 (owner #55): the Connector fill is off in every reviewer session, so "Hoàn
    # tác: điền lại" is refused by name here instead of the fill queue's incidental 404.
    ("POST", _R + "demo_shopee_recommendations:recommendation_revert_fill"): (
        "Hoàn tác: điền lại (Connector fill is off for reviewers)"
    ),
}
#: Seller routes neither day-to-day shop work nor named on the closed list, kept refused on
#: every pin until the owner decides -- and the two the owning module refuses a reviewer.
HELD_ROUTES: dict[tuple[str, str], str] = {
    (_GET, _R + "me:get_privacy"): "owner ask: privacy read",
    (_GET, _R + "businesses:list_businesses"): "owner ask: business list",
    (_GET, _R + "debug_tiktok:verify_tiktok_connection"): "owner ask: TikTok debug check",
    (_GET, _R + "ingest:get_shop_ingest_status"): "owner ask: Connector ingest status",
    ("POST", _R + "demo_shopee_reco_execution:post_reconcile"): (
        "Connector re-check (owner #50: stays refused); it queues Connector work"
    ),
}

#: batch-1120 (owner U6, reviewed by juli-ai-v2-ed): the Juli tab. On the allowlist for every
#: pin; :func:`admit_juli_pin` (called by the route once the shop is entered) admits them ONLY on
#: a live pin (the ``sample`` shop or Juli's writable sandbox; "Gửi" on the sample shop too since
#: batch-1201, #177) -- any other pin: 403 ``read_only``, audited. They write Juli's own rows of
#: that shop; nothing outbound.
JULI_PIN_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        (_GET, _R + "juli_agent:list_templates"),  # /v1/demo/juli/templates
        ("POST", _R + "juli_agent:ask"),  # /v1/demo/juli/ask
        (_GET, _R + "juli_agent:stream_message_events"),  # …/messages/{id}/events
        ("POST", _R + "juli_agent:cancel_message"),  # …/messages/{id}/cancel
        (_GET, _R + "juli_agent:list_conversations"),  # /v1/demo/juli/conversations
        (_GET, _R + "juli_agent:get_conversation"),  # …/conversations/{id}
        ("POST", _R + "juli_agent:send_card"),  # …/cards/{draft_ref}/send
        ("POST", _R + "juli_agent:dismiss_card"),  # …/cards/{draft_ref}/dismiss
        (_GET, _R + "juli_agent:juli_enabled"),  # /v1/demo/juli/enabled
    }
)
#: The rail's status read: answers ``{enabled}`` on EVERY pin (false off the Juli pins), never
#: refused or audited -- it reads no shop data.
JULI_STATUS_ENDPOINT: tuple[str, str] = (_GET, _R + "juli_agent:juli_enabled")
#: The Juli writes (each sample-pin one audited ``reviewer_sample_write``: route + shop only).
JULI_PIN_WRITE_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    key for key in JULI_PIN_ENDPOINTS if key[0] != _GET
)

#: batch-1201 (owner 2026-12-01; #159 Q4, #160): the JSON reads of Tổng quan / Phân tích / Sản phẩm,
#: on EVERY pin. W3 serves a TikTok shop through these routes, so a sample-only list left the
#: reviewer's TikTok pins without numbers (403, 2026-11-30). They write nothing; a masked pin reads
#: them through the identity mask and names a product by its alias (:func:`reviewer_item_id`). The
#: Excel exports are not here (:data:`LIVE_PIN_ROUTES`).
ANALYTICS_READ_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    (_GET, _R + "demo_shopee_analytics:" + name)
    for name in (
        "shopee_overview",
        "shopee_matrix",
        "shopee_critical",
        "shopee_ranking",
        "shopee_product",
        "shopee_channel_split",
        "shopee_channel_split_products",
        "shopee_channel_split_combined",  # B8 A10: the two reads above in one trip
        "shopee_metric_view",
        "shopee_kol_section",
        "shopee_kols",
        "shopee_product_kols",
    )
)


#: Contract §2. Keyed by the matched endpoint (``module:function``) and method:
#: unambiguous whatever router prefix a route sits under (FastAPI ≥ 0.13x keeps
#: only the innermost router's prefix in ``route.path``). A renamed or moved
#: endpoint drops off the list -- refused, never widened.
#: ``tests/unit/test_reviewer_no_write.py`` pins each entry to its URL template.
ALLOWED_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        (_GET, _R + "shops:list_shops"),  # /v1/shops
        (_GET, _R + "shops:get_current_shop"),  # /v1/shops/me
        (_GET, _R + "shops:get_current_shop_term"),  # /v1/shops/me/term
        (_GET, _R + "shops:get_current_shop_permissions"),  # /v1/shops/me/permissions
        # owner Q154: a read; the sample shop has no grant, so it answers not_connected
        (_GET, _R + "tiktok_ads:tiktok_ads_status"),  # /v1/tiktok-ads/status
        # SAPI-C1: a read; the sample shop has no Shopee grant, so every app is not_connected
        (_GET, _R + "auth_shopee:shopee_connection_status"),  # /v1/auth/shopee/status
        (_GET, _R + "shops:get_current_shop_onboarding"),  # /v1/shops/me/onboarding
        (_GET, _R + "demo_analysis:get_demo_analysis"),  # /v1/demo/analysis
        (_GET, _R + "demo_analysis:get_demo_metric_ranking"),  # /v1/demo/analysis/rankings
        (_GET, _R + "demo_decisions:list_demo_decisions"),  # /v1/demo/decisions
        (_GET, _R + "demo_decisions:get_demo_decision"),  # /v1/demo/decisions/{id}
        (_GET, _R + "demo_decisions:list_card_lifecycle"),  # /v1/demo/decisions/lifecycle
        (_GET, _R + "agent_runs:list_demo_runs"),  # /v1/demo/runs
        (_GET, _R + "demo_run_flows:get_demo_run"),  # /v1/demo/runs/{run_id}
        (_GET, _R + "demo_run_changes:get_run_changes"),  # …/changes
        (_GET, _R + "demo_run_flows:get_run_instructions"),  # …/instructions
        (_GET, _R + "demo_run_flows:get_run_measurement"),  # …/measurement
        (_GET, _R + "demo_run_changes:list_revert_questions"),  # /v1/demo/revert-questions
        (_GET, _R + "demo_rules:get_shop_rules"),  # /v1/demo/rules
        (_GET, _R + "demo_content_analysis:list_content_analyses"),  # /v1/demo/content-analysis
        (_GET, _R + "demo_content_analysis:get_content_analysis"),  # …/{analysis_id}
        (_GET, _R + "reviewer:reviewer_me"),  # /v1/reviewer/me
        # batch-1201 s4 (owner #49 / #54): the data export; the route itself admits only a live
        # pin (``enter_export_shop``), a masked pin and no pin are refused there.
        (_GET, _R + "me:get_export"),  # /v1/me/export
        ("POST", _R + "reviewer:simulate_decision"),  # /v1/reviewer/decisions/{id}/simulate
    }
    | {
        # P64 (D73): the live sandbox routes. On the allowlist for every pin; each one
        # refuses unless the pin is a writable sandbox shop (``require_sandbox_pin``).
        (_GET, _R + "reviewer:reviewer_shop"),  # /v1/reviewer/shop
        ("POST", _R + "reviewer:reviewer_sync_shop"),  # /v1/reviewer/shop/sync
    }
    | JULI_PIN_ENDPOINTS
    | SANDBOX_ONLY_ENDPOINTS
    | ANALYTICS_READ_ENDPOINTS
)


#: The writes audited ``reviewer_sample_write`` on the sample pin: the live-pin writes and the
#: run / rule writes. The Juli tab's own are audited by :func:`admit_juli_pin`.
SAMPLE_AUDITED_ENDPOINTS: frozenset[tuple[str, str]] = LIVE_PIN_WRITE_ENDPOINTS | frozenset(
    key for key in SANDBOX_ONLY_ENDPOINTS if key[0] != _GET
)


#: batch-1201 s4 (#58): Duyệt on an agent card, refused on the sample pin by the route itself
#: (:func:`refuse_sample_agent_card`) before any run; never audited as a sample write.
SAMPLE_REFUSED_APPROVE: tuple[str, str] = ("POST", _R + "demo_execution:approve_demo_decision")


_DENIED_DETAIL = {
    "unknown": "Tài khoản đối tác không hợp lệ",
    "revoked": "Tài khoản đối tác này đã bị thu hồi",
    "expired": "Tài khoản đối tác này đã hết hạn",
    "read_only": "Tài khoản đối tác chỉ xem · thao tác này bị chặn",
    "unconfigured": "Tài khoản đối tác chưa sẵn sàng",
    "shop": "Shop not accessible",
    # P64 (D73): a live sandbox route on a pin that is not a writable sandbox shop.
    "sandbox_only": "Chỉ dùng được với shop sandbox của Juli",
    # P64 (D73): the simulation on a live sandbox pin (the real routes replace it).
    "sandbox_live": "Shop sandbox thực thi thật · không dùng mô phỏng",
    # P100 S2-D / #181: the pin's one live draft of this type for this product is used.
    "sample_llm_quota": "Dữ liệu mẫu: đã dùng lượt viết lại bằng AI cho sản phẩm này",
    "sandbox_llm_quota": "Đã dùng lượt soạn bằng AI cho sản phẩm này",
    # batch-1201 s4 (#58): Duyệt on an agent card of the sample shop (no run is created).
    "sample_agent_card": "Dữ liệu mẫu: thẻ này không chạy được",
}


@dataclass
class ReviewerContext:
    account: ReviewerAccount
    platform: str
    #: The SELECTED pinned (real) shop id -- never sent to the reviewer when masked. None:
    #: no pin (``REVIEWER_SHOP_ID(S)`` unset), the reviewer sees the demo's sample shop.
    shop_id: uuid.UUID | None
    alias_id: uuid.UUID | None
    dictionary: MaskDictionary | None = None
    shop: Shop | None = field(default=None, repr=False)
    #: P64 (D73): what the pinned shop is, set when the shop is entered. None until
    #: then -- the mask stays on (fail closed).
    pin: PinMode | None = None
    #: P64 (D73.4): the request is one of :data:`SANDBOX_ONLY_ENDPOINTS` -- refused unless
    #: the pin is a writable sandbox shop.
    sandbox_only: bool = False
    #: The request's method and matched endpoint (the refusal audit names them).
    method: str = ""
    endpoint: str | None = None
    #: P69b: the pinned shop's row + mode from the gate's identity load (None: no pin,
    #: or the shop does not exist -- the shop entry then takes the ops path and refuses).
    pinned: reviewer_service.pin_cache.PinnedShop | None = field(default=None, repr=False)
    #: P74-A (D77): every configured pin, default first (``shop_id`` is one of them).
    pins: tuple[uuid.UUID, ...] = ()
    #: batch-1201: the request is one of :data:`LIVE_PIN_ENDPOINTS` -- the shop entry refuses it
    #: unless the pin it enters is a live one (sample, or the writable sandbox).
    live_only: bool = False
    #: P100 S2-G: the request writes (:data:`SAMPLE_AUDITED_ENDPOINTS`) -- audited once by the
    #: shop entry (``reviewer_sample_write``) when the pin is the sample shop.
    sample_write: bool = False
    #: batch-1201 s4 (#51): the request is a newly opened live-pin write
    #: (:data:`LIVE_PIN_WRITE_ENDPOINTS`) -- audited ``reviewer_sandbox_write`` on the sandbox pin.
    live_write: bool = False
    #: The request path (the write audit names it; ids only, no PII).
    path: str | None = None
    sample_write_audited: bool = field(default=False, repr=False)

    @property
    def mask_enabled(self) -> bool:
        return self.pin is None or self.pin.mask

    def mask_dictionary(self) -> MaskDictionary:
        return self.dictionary or MaskDictionary(shop_id=self.shop_id, alias_id=self.alias_id)


def reviewer_context(request: Request) -> ReviewerContext | None:
    value = getattr(request.state, STATE_KEY, None)
    return value if isinstance(value, ReviewerContext) else None


def sandbox_run_viewer(request: Request) -> RunViewer | None:
    """P66: a reviewer on the writable sandbox pin sees its own runs and the shop's runs
    since its account was created -- not the team's older verification runs (C7)."""
    context = reviewer_context(request)
    pin = context.pin if context is not None else None
    if context is None or pin is None or not pin.sandbox:
        return None
    return RunViewer(user_id=context.account.user_id, since=context.account.created_at)


class ConfirmedWriteOut(BaseModel):
    """P67 (D75 Q2): what a sandbox reviewer's run wrote on TikTok (``agent_runs.ConfirmedWrite``):
    ``create_product`` / ``create_promotion`` / ``listing_edit`` / ``price_edit``, the TikTok
    id, when TikTok confirmed it, the discount and the listing fields changed."""

    model_config = ConfigDict(from_attributes=True)

    kind: str
    tiktok_id: str | None = None
    confirmed_at: str | None = None
    discount_pct: int | None = None
    fields: list[str] = Field(default_factory=list)


def confirmed_write_out(value: object | None) -> ConfirmedWriteOut | None:
    return ConfirmedWriteOut.model_validate(value) if value is not None else None


def deny(code: str, *, status_code: int = status.HTTP_403_FORBIDDEN) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=_DENIED_DETAIL[code],
        headers={REVIEWER_DENIED_HEADER: code},
    )


def route_key(endpoint: object) -> str | None:
    """``module:function`` of a route endpoint, or None.

    A route module moved to ``juli_backend.domains.<d>.api.<mod>`` (split Phase 2) keeps its old
    key ``juli_backend.api.routes.<mod>``, so the allowlist and the audit rows do not change.
    """
    module = getattr(endpoint, "__module__", None)
    name = getattr(endpoint, "__qualname__", None)
    if not isinstance(module, str) or not isinstance(name, str):
        return None
    moved = _DOMAIN_ROUTE_MODULE.fullmatch(module)
    return f"{_R + moved.group(1) if moved else module}:{name}"


def endpoint_key(request: Request) -> str | None:
    """``module:function`` of the endpoint FastAPI matched (``route_key``), or None."""
    return route_key(request.scope.get("endpoint"))


def is_allowed(method: str, endpoint: str | None) -> bool:
    return endpoint is not None and (method.upper(), endpoint) in ALLOWED_ENDPOINTS


def _is_live(pin: PinMode | None) -> bool:
    """A live pin: the sample shop, or Juli's writable sandbox."""
    return pin is not None and (pin.sample or (pin.sandbox and pin.writes_enabled))


def _live_pin_selected(
    pinned: reviewer_service.pin_cache.PinnedShop | None, shop_id: uuid.UUID | None
) -> bool:
    """The gate's own load says the selected pin is a live one (else False)."""
    return (
        shop_id is not None
        and pinned is not None
        and pinned.shop_id == shop_id
        and _is_live(pinned.pin)
    )


async def _audit_refusal(
    session: AsyncSession,
    account: ReviewerAccount,
    *,
    shop_id: uuid.UUID | None,
    method: str,
    endpoint: str | None,
    path: str | None,
    reason: str | None = None,
) -> None:
    """A refused reviewer request: one ``reviewer_read_refused`` / ``_write_refused`` row."""
    action = (
        audit.ACTION_REVIEWER_READ_REFUSED
        if method in (_GET, "HEAD", "OPTIONS")
        else audit.ACTION_REVIEWER_WRITE_REFUSED
    )
    after: dict[str, Any] = {"platform": account.platform, "method": method, "endpoint": endpoint}
    if path is not None:
        after["path"] = path
    if reason is not None:
        after["reason"] = reason
    await audit.record(session, account.actor, action, shop_id=shop_id, after=after)
    await session.commit()


async def reviewer_gate(request: Request, session: AsyncSession, token: VerifiedToken) -> None:
    """Refuse (raise) or admit a reviewer request; see the module docstring."""
    # P64 (D73 Q6 layer 2): before anything else, so even a refused request is marked.
    mark_reviewer_session()
    method = request.method.upper()
    template = endpoint_key(request)
    # D42 amendment (2026-10-15): the pin is optional. Unset, the reviewer has
    # no shop (sample mode in the UI); the allowlist below is unchanged.
    # P74-A (D77): several pins; ``X-Shop-Id`` selects one (no header: the default).
    # Selection only -- the shop entry still refuses a value the selected pin does not take.
    pins = reviewer_service.config.reviewer_shop_ids()
    shop_id = reviewer_service.config.select_pin(pins, request.headers.get("x-shop-id"))
    # P69b: account, users row and pinned shop -- cached, else ONE load per concurrent
    # burst for this verified sub (single flight), in three statements on Postgres.
    identity = await reviewer_service.identity.load_identity(session, token.user_id, shop_id)
    account = identity.account
    if account is None or account.platform != token.reviewer_platform:
        await session.rollback()
        logger.warning("reviewer_unknown", extra={"user_id": str(token.user_id)})
        raise deny("unknown")
    state = account.status()
    if state != reviewer_service.accounts.STATUS_ACTIVE:
        await session.rollback()
        logger.info("reviewer_denied", extra={"user_id": str(token.user_id), "state": state})
        raise deny(state)
    key = (method, template)
    live_route = key in LIVE_PIN_ENDPOINTS
    if not is_allowed(method, template) and not (
        live_route and _live_pin_selected(identity.pinned, shop_id)
    ):
        action = (
            audit.ACTION_REVIEWER_READ_REFUSED
            if method in (_GET, "HEAD", "OPTIONS")
            else audit.ACTION_REVIEWER_WRITE_REFUSED
        )
        await audit.record(
            session,
            account.actor,
            action,
            shop_id=shop_id,
            after={
                "platform": account.platform,
                "method": method,
                "endpoint": template,
                "path": request.url.path,
            },
        )
        await session.commit()
        logger.warning(
            "reviewer_request_refused",
            extra={"platform": account.platform, "method": method, "endpoint": template},
        )
        raise deny("read_only")
    if shop_id is None and (method, template) in SANDBOX_ONLY_ENDPOINTS:
        # P64 (D73.4): no pin, no sandbox -- refused (and audited) before any shop lookup.
        await _audit_sandbox_refusal(
            session, account, shop_id=None, method=method, endpoint=template, path=request.url.path
        )
        raise deny("sandbox_only")
    if token.session_id and token.session_id != account.last_session_id:
        if await reviewer_service.accounts.claim_sign_in(session, account, token.session_id):
            await audit.record(
                session,
                account.actor,
                audit.ACTION_REVIEWER_SIGN_IN,
                shop_id=shop_id,
                after={"platform": account.platform, "session_id": token.session_id},
            )
        # The claim (and its audit) are writes: committed here, exactly as before. The
        # committed row now holds this session id, so the next request needs no claim.
        await session.commit()
        reviewer_service.accounts.remember_signed_in(account, token.session_id)
    elif identity.user_values is None:
        # ``load_authenticated_user`` (a first sighting, or no users row read) starts
        # from a clean session, as before P69b.
        await session.commit()
    # P69b: otherwise nothing was written and nothing is committed. The identity load
    # restored the role in its own statement; the route's shop entry sets the shop's
    # tenant scope next, as on every warm request.
    if identity.user_values is not None:
        setattr(request.state, REVIEWER_USER_STATE_KEY, identity.user_values)
    logger.info(
        "reviewer_request",
        extra={"platform": account.platform, "method": method, "endpoint": template},
    )
    setattr(
        request.state,
        STATE_KEY,
        ReviewerContext(
            account=account,
            platform=account.platform,
            shop_id=shop_id,
            alias_id=(
                reviewer_service.config.shop_alias_id(shop_id) if shop_id is not None else None
            ),
            sandbox_only=(method, template) in SANDBOX_ONLY_ENDPOINTS,
            live_only=live_route,
            # #58: Duyệt on a sample agent card is refused by the route, never audited as a write
            sample_write=key in SAMPLE_AUDITED_ENDPOINTS and key != SAMPLE_REFUSED_APPROVE,
            live_write=key in LIVE_PIN_WRITE_ENDPOINTS,
            path=request.url.path,
            method=method,
            endpoint=template,
            pinned=identity.pinned,
            pins=pins,
        ),
    )


async def enter_reviewer_shop(
    session: AsyncSession, context: ReviewerContext, x_shop_id: str | None
) -> Shop:
    """The pinned shop, in its read scope; ``X-Shop-Id`` must be the alias (None: skip check)."""
    if context.shop_id is None:
        raise deny("shop")
    sent = x_shop_id.strip().lower() if x_shop_id is not None else None
    # P64 (D73): unmasked, the sandbox shop is shown under its real id, so that id is
    # accepted too -- but only once the shop is known to be the sandbox (checked below).
    if sent is not None and sent not in (str(context.alias_id), str(context.shop_id)):
        logger.warning("reviewer_shop_refused", extra={"platform": context.platform})
        raise deny("shop")
    shop = context.shop
    if shop is None:
        shop = await _enter_pinned_shop(session, context, context.shop_id)
    if sent == str(context.shop_id) and sent != str(context.alias_id) and context.mask_enabled:
        logger.warning("reviewer_shop_refused", extra={"platform": context.platform})
        raise deny("shop")
    if context.live_only and not _is_live(context.pin):
        # A live-pin route, and the pin entered is not live (the gate admitted it on its own
        # load; checked again here, fail closed).
        logger.warning("reviewer_live_route_refused", extra={"platform": context.platform})
        await _audit_refusal(
            session,
            context.account,
            shop_id=context.shop_id,
            method=context.method,
            endpoint=context.endpoint,
            path=None,
        )
        raise deny("read_only")
    if context.sandbox_only and not _is_live(context.pin):
        # P64 (D73.4): a seller run route on a pin that is neither Juli's writable sandbox
        # nor (batch-1201) the sample shop.
        logger.warning(
            "reviewer_sandbox_route_refused",
            extra={
                "platform": context.platform,
                "reason": context.pin.writes_disabled_reason if context.pin else None,
            },
        )
        await _audit_sandbox_refusal(
            session,
            context.account,
            shop_id=context.shop_id,
            method=context.method,
            endpoint=context.endpoint,
            path=None,
        )
        raise deny("sandbox_only")
    audited = False
    if (
        context.sample_write
        and not context.sample_write_audited
        and context.pin is not None
        and context.pin.sample
    ):
        await _audit_sample_write(session, context)
        audited = True
    if (
        context.live_write
        and not context.sample_write_audited
        and context.pin is not None
        and context.pin.sandbox
        and context.pin.writes_enabled
    ):
        await _audit_sample_write(session, context, action=audit.ACTION_REVIEWER_SANDBOX_WRITE)
        audited = True
    if audited:
        # Committed now, on both live pins (the route has written nothing yet): several of these
        # routes only queue work, answer without a commit or roll back a refusal, which would
        # drop the row (s4 verifier F5, owner #67). The commit ends the transaction's tenant
        # scope, so it is applied again before the route runs.
        await session.commit()
        await _apply_tenant_context_to_session(session, shop.id, shop.user_id)
    return shop


async def refuse_llm_quota(session: AsyncSession, context: ReviewerContext) -> HTTPException:
    """P100 S2-D / #181: the pin's one live draft of this type for this product is used --
    audit it, answer 403.

    Joins the route's transaction like :func:`_audit_sample_write` (the route commits); flushed
    first, so nothing of the route's is flushed as ``juli_ops`` (P72).
    """
    sample = context.pin is not None and context.pin.sample
    code = "sample_llm_quota" if sample else "sandbox_llm_quota"
    await session.flush()
    await audit.record(
        session,
        context.account.actor,
        audit.ACTION_REVIEWER_WRITE_REFUSED,
        shop_id=context.shop_id,
        after={
            "platform": context.platform,
            "method": context.method,
            "endpoint": context.endpoint,
            "path": context.path,
            "reason": code,
        },
    )
    logger.info("reviewer_llm_quota", extra={"endpoint": context.endpoint, "reason": code})
    return deny(code)


async def refuse_queued_draft(session: AsyncSession, context: ReviewerContext) -> HTTPException:
    """#181, for a draft the worker would make (content upload / redraft): drop the route's
    pending rows, audit the used-up draft (committed), answer 403."""
    await session.rollback()
    refusal = await refuse_llm_quota(session, context)
    await session.commit()
    return refusal


async def refuse_sample_agent_card(
    session: AsyncSession, context: ReviewerContext
) -> HTTPException:
    """#58: Duyệt on an agent card of the sample shop -- refused before the route writes anything
    (the shop entry wrote no ``reviewer_sample_write`` row for it): audits the refusal (committed)
    and returns 403 ``sample_agent_card``; the card is unchanged."""
    await _audit_refusal(
        session,
        context.account,
        shop_id=context.shop_id,
        method=context.method,
        endpoint=context.endpoint,
        path=context.path,
        reason="sample_agent_card",
    )
    logger.info("reviewer_sample_agent_card_refused", extra={"endpoint": context.endpoint})
    return deny("sample_agent_card")


async def enter_export_shop(
    session: AsyncSession, request: Request, x_shop_id: str | None
) -> Shop | None:
    """batch-1201 s4 (owner #49 / #54): the shop a reviewer's data export holds.

    None for a seller (the export is unchanged). A reviewer: the selected pin's shop, entered in
    its tenant scope, only when the pin is live (the sample shop or Juli's writable sandbox); a
    masked pin is refused (403 ``read_only``, audited) until its own batch, and no pin is 403
    ``shop``.
    """
    context = reviewer_context(request)
    if context is None:
        return None
    shop = await enter_reviewer_shop(session, context, x_shop_id)
    if not _is_live(context.pin):
        logger.warning("reviewer_export_refused", extra={"platform": context.platform})
        await _audit_refusal(
            session,
            context.account,
            shop_id=context.shop_id,
            method=context.method,
            endpoint=context.endpoint,
            path=context.path,
            reason="export_masked_pin",
        )
        raise deny("read_only")
    return shop


def live_pin_reviewer(request: Request) -> ReviewerContext | None:
    """The reviewer context of a request that entered a live pin; None for a seller (and for a
    reviewer on any other pin, which the gate never lets reach a capped draft)."""
    context = reviewer_context(request)
    return context if context is not None and _is_live(context.pin) else None


async def _audit_sample_write(
    session: AsyncSession,
    context: ReviewerContext,
    *,
    action: str = audit.ACTION_REVIEWER_SAMPLE_WRITE,
) -> None:
    """P100 S2-G: one ``reviewer_sample_write`` row for an admitted sample-shop write -- and
    (batch-1201 s4, #51) one ``reviewer_sandbox_write`` row for a newly opened write on the
    sandbox pin.

    No commit here: :func:`enter_reviewer_shop` commits it before the route runs (s4 fix, F5),
    so it stays whatever the route answers; ``admit_juli_pin``'s row joins the route's
    transaction. Written before the route writes anything, so nothing of the route's is flushed
    as ``juli_ops`` (P72). Route and shop only -- no name, no e-mail body.
    """
    assert context.pin is not None and (context.pin.sample or context.pin.sandbox)
    await session.flush()
    await audit.record(
        session,
        context.account.actor,
        action,
        shop_id=context.shop_id,
        after={
            "platform": context.platform,
            "method": context.method,
            "endpoint": context.endpoint,
            "path": context.path,
        },
    )
    context.sample_write_audited = True
    logger.info(
        action,
        extra={
            "platform": context.platform,
            "method": context.method,
            "endpoint": context.endpoint,
        },
    )


async def _enter_pinned_shop(
    session: AsyncSession, context: ReviewerContext, shop_id: uuid.UUID
) -> Shop:
    """Enter the pinned shop's tenant scope and learn what the pin is (P69: cached facts).

    P69b: the gate's identity load normally hands the pinned facts over
    (``context.pinned``: read in the fused identity statement or cached). A pin-cache
    hit (``services/reviewer/pin_cache``, the reviewer identity TTL) skips
    the ops read and the pin classification -- seven round trips -- but STILL applies the
    shop's tenant scope (one ``set_config`` statement) to this request's transaction, so
    RLS narrows every query exactly as on a miss.
    """
    pinned = context.pinned
    if pinned is None or pinned.shop_id != shop_id:
        pinned = reviewer_service.pin_cache.cached(shop_id)
    if pinned is not None:
        shop = pinned.shop()
        await _apply_tenant_context_to_session(session, shop.id, shop.user_id)
        pin = pinned.pin
    else:
        found = await reviewer_service.enter_shop_read_scope(session, shop_id)
        if found is None:
            logger.error("reviewer_shop_missing")
            raise deny("unconfigured", status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
        shop = found
        pin = await reviewer_service.sandbox.classify_pin(session, shop.id)
        reviewer_service.pin_cache.remember(shop, pin)
    set_tenant_context(shop.id, shop.user_id)
    context.pin = pin
    if pin.mask:
        # The identity mask's dictionary (cached per shop); Juli's own sandbox shop is
        # shown unmasked (D73 Q1/Q2), and so is the synthetic sample shop (P100 S2-B),
        # so neither needs one.
        context.dictionary = await reviewer_service.catalog.load_dictionary(session, shop)
    context.shop = shop
    return shop


@dataclass(frozen=True)
class ReviewerShopOption:
    """One pin as the reviewer's shop list shows it (P74-A, D77).

    A masked pin is described ONLY by its alias id and its masked display name, built
    here -- not left to the response mask, which uses the SELECTED pin's dictionary and is
    off altogether when the selected pin is the sandbox. Juli's own sandbox shop is shown
    as it is (D73 Q1/Q2), and so is the synthetic sample shop (P100 S2-B, read-only).
    """

    id: str
    name: str
    mode: str
    writes_enabled: bool
    tiktok_shop_id: str | None
    is_active: bool
    platform: Literal["tiktok", "shopee"] = "tiktok"


def _platform(shop: Shop) -> Literal["tiktok", "shopee"]:
    return "shopee" if shop.platform == "shopee" else "tiktok"


def _shop_option(shop: Shop, pin: PinMode) -> ReviewerShopOption:
    if pin.mask:
        return ReviewerShopOption(
            id=str(reviewer_service.config.shop_alias_id(shop.id)),
            name=reviewer_service.masking.title_alias("shop", (shop.shop_name or "").strip()),
            mode=pin.mode,
            writes_enabled=False,
            tiktok_shop_id=None,
            is_active=bool(shop.is_active),
            platform=_platform(shop),
        )
    return ReviewerShopOption(
        id=str(shop.id),
        name=shop.shop_name,
        mode=pin.mode,
        writes_enabled=pin.writes_enabled,
        tiktok_shop_id=shop.tiktok_shop_id,
        is_active=bool(shop.is_active),
        platform=_platform(shop),
    )


async def _other_pin(session: AsyncSession, shop_id: uuid.UUID) -> tuple[Shop, PinMode] | None:
    """A pin that is NOT the selected one: its row and mode, for the shop list only.

    From the pin cache, else read in that shop's scope and classified on its own (and
    cached). The caller re-enters the selected pin's scope afterwards.
    """
    pinned = reviewer_service.pin_cache.cached(shop_id)
    if pinned is not None:
        return pinned.shop(), pinned.pin
    found = await reviewer_service.enter_shop_read_scope(session, shop_id)
    if found is None:
        logger.error("reviewer_shop_missing")
        return None
    pin = await reviewer_service.sandbox.classify_pin(session, found.id)
    reviewer_service.pin_cache.remember(found, pin)
    return found, pin


async def reviewer_shop_options(
    session: AsyncSession, context: ReviewerContext
) -> list[ReviewerShopOption]:
    """Every pin the reviewer may switch to, default first (P74-A, D77); [] with no pin.

    Leaves the request in the SELECTED pin's tenant scope, as ``enter_reviewer_shop`` does.
    """
    if context.shop_id is None:
        return []
    others: dict[uuid.UUID, tuple[Shop, PinMode]] = {}
    for shop_id in context.pins:
        if shop_id != context.shop_id:
            loaded = await _other_pin(session, shop_id)
            if loaded is not None:
                others[shop_id] = loaded
    selected = await enter_reviewer_shop(session, context, None)
    if others:
        # Reading another pin moved the tenant scope; put the selected pin's back.
        await _apply_tenant_context_to_session(session, selected.id, selected.user_id)
        set_tenant_context(selected.id, selected.user_id)
    options: list[ReviewerShopOption] = []
    for shop_id in context.pins:
        if shop_id == context.shop_id and context.pin is not None:
            options.append(_shop_option(selected, context.pin))
        elif shop_id in others:
            options.append(_shop_option(*others[shop_id]))
    return options


async def _audit_sandbox_refusal(
    session: AsyncSession,
    account: ReviewerAccount,
    *,
    shop_id: uuid.UUID | None,
    method: str,
    endpoint: str | None,
    path: str | None,
) -> None:
    """A refused sandbox-only run route, audited like any refused reviewer request."""
    action = (
        audit.ACTION_REVIEWER_READ_REFUSED
        if method in (_GET, "HEAD", "OPTIONS")
        else audit.ACTION_REVIEWER_WRITE_REFUSED
    )
    after: dict[str, Any] = {
        "platform": account.platform,
        "method": method,
        "endpoint": endpoint,
        "reason": "sandbox_only",
    }
    if path is not None:
        after["path"] = path
    await audit.record(session, account.actor, action, shop_id=shop_id, after=after)
    await session.commit()


def _sandbox_writable(context: ReviewerContext) -> bool:
    return context.pin is not None and context.pin.sandbox and context.pin.writes_enabled


async def require_sandbox_pin(
    session: AsyncSession, context: ReviewerContext | None, x_shop_id: str | None
) -> Shop:
    """The pinned shop, only when it is a writable sandbox shop (D73 Q6 layer 1); else 403."""
    if context is None:
        # A seller (non-reviewer) session never reaches a reviewer-only route.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Reviewer only")
    shop = await enter_reviewer_shop(session, context, x_shop_id)
    if not _sandbox_writable(context):
        logger.warning(
            "reviewer_sandbox_route_refused",
            extra={
                "platform": context.platform,
                "reason": context.pin.writes_disabled_reason if context.pin else None,
            },
        )
        raise deny("sandbox_only")
    return shop


async def reviewer_item_id(
    request: Request, session: AsyncSession, shop_id: uuid.UUID, value: str | None
) -> str | None:
    """The product id a route should read for ``value``.

    A masked pin only ever receives product aliases, so an alias it sends back is turned into the
    shop's own item id (its own tenant scope). Every other request, and an alias that names no
    product of the shop, keeps ``value`` (the latter is then simply not found).
    """
    context = reviewer_context(request)
    if value is None or context is None or not context.mask_enabled:
        return value
    return await reviewer_service.catalog.item_id_for_alias(session, shop_id, value)


def juli_pin_admitted(context: ReviewerContext) -> bool:
    """The pin has the Juli tab: the sample shop or Juli's writable sandbox."""
    return _is_live(context.pin)


async def admit_juli_pin(session: AsyncSession, context: ReviewerContext) -> None:
    """batch-1120: a reviewer on a Juli tab route, once its shop is entered (else 403).

    Admitted on a live pin (the ``sample`` shop or Juli's writable sandbox). Any other pin --
    masked real shop, read-only sandbox -- answers 403 ``read_only`` with the usual refusal audit
    row. A sample-pin write is audited ``reviewer_sample_write`` (route and shop only, never the
    question's text), joining the route's transaction.
    """
    key = (context.method, context.endpoint or "")
    sample = context.pin is not None and context.pin.sample
    if key not in JULI_PIN_ENDPOINTS or not juli_pin_admitted(context):
        logger.warning("reviewer_juli_route_refused", extra={"platform": context.platform})
        await _audit_refusal(
            session,
            context.account,
            shop_id=context.shop_id,
            method=context.method,
            endpoint=context.endpoint,
            path=None,
        )
        raise deny("read_only")
    if sample and key in JULI_PIN_WRITE_ENDPOINTS and not context.sample_write_audited:
        await _audit_sample_write(session, context)


async def audit_reviewer_run_action(
    session: AsyncSession,
    request: Request,
    action: str,
    *,
    shop_id: uuid.UUID,
    after: dict[str, Any],
) -> None:
    """P64 (D73.4): audit a reviewer's run action on a seller route (no-op for a seller, and on
    the sample pin, whose writes the shop entry audits ``reviewer_sample_write``).

    No commit: the row joins the route's own transaction.

    P72: the route's own pending writes are flushed FIRST, as the request's role
    (``juli_app``). ``audit.record`` runs in ``ops_role`` (``SET LOCAL ROLE juli_ops``) and
    flushes on the way out; anything still pending then -- the Hoàn tác route's
    ``close_card`` UPDATE -- was sent as ``juli_ops``, which may not write seller tables
    (``permission denied for table action_cards``, production 2026-10-28).
    """
    context = reviewer_context(request)
    if context is None or (context.pin is not None and context.pin.sample):
        return
    await session.flush()
    await audit.record(
        session,
        context.account.actor,
        action,
        shop_id=shop_id,
        after={"platform": context.platform, **after},
    )


async def reviewer_started_run(session: AsyncSession, request: Request, run: Any) -> bool:
    """P66 / P70: whether a sandbox reviewer may act on ``run`` as its starter.

    Always ``True`` for a seller request. For a reviewer: whether the reviewer approved the
    run's card (the same rule as ``started_by_viewer`` on the runs list,
    ``services/agent_runs/listing._approved_by``) -- a reviewer never reverts the team's own
    verification runs, whatever the UI shows.
    """
    context = reviewer_context(request)
    if context is None:
        return True
    if run.action_card_id is None:
        return False
    found = await session.execute(
        select(ActionCardApproval.id)
        .where(
            ActionCardApproval.action_card_id == run.action_card_id,
            ActionCardApproval.approved_by_user_id == context.account.user_id,
        )
        .limit(1)
    )
    return found.first() is not None


async def audit_reviewer_confirmation(
    session: AsyncSession, request: Request, run: Any, *, tool_call_id: str, decision: str
) -> None:
    """P64 (D73.3/D73.4): a reviewer's run confirmation, audited (no-op for a seller).

    ``reviewer_sandbox_create_product`` for the sandbox ``create_product`` run,
    ``reviewer_sandbox_create_promotion`` for ``create_promotion`` (P65, D74), else
    ``reviewer_sandbox_execute``.
    """
    from juli_backend.services.agent import playbooks

    create = run.workflow_key == playbooks.CREATE_PRODUCT_WORKFLOW_KEY
    promotion = run.workflow_key == playbooks.CREATE_PROMOTION_WORKFLOW_KEY
    action = (
        audit.ACTION_REVIEWER_SANDBOX_CREATE_PRODUCT
        if create
        else audit.ACTION_REVIEWER_SANDBOX_CREATE_PROMOTION
        if promotion
        else audit.ACTION_REVIEWER_SANDBOX_EXECUTE
    )
    after: dict[str, Any] = {
        "run_id": str(run.id),
        "tool_call_id": tool_call_id,
        "decision": decision,
        "workflow_key": run.workflow_key,
    }
    # P64: what the approve will execute -- the seller's edit when there is one.
    state = run.state if isinstance(run.state, dict) else {}
    pending = state.get("pending_confirmation")
    if decision == "approve" and isinstance(pending, dict):
        edited = pending.get("edited_fields")
        if isinstance(edited, list) and edited:
            after["edited_fields"] = list(edited)
        arguments = pending.get("arguments")
        fields = (
            ("title", "description")
            if create
            else ("product_ids", "discount_pct", "end_date", "promotion_title")
            if promotion
            else ()
        )
        if isinstance(arguments, dict):
            for field in fields:
                if arguments.get(field) is not None:
                    after[field] = arguments[field]
    await audit_reviewer_run_action(session, request, action, shop_id=run.shop_id, after=after)


# -- response mask ------------------------------------------------------------------------


def _headers_without_length(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    return [(k, v) for k, v in headers if k.lower() != b"content-length"]


def masked_body(context: ReviewerContext, body: bytes) -> tuple[int | None, bytes]:
    """(override status or None, new body) for one reviewer response body."""
    if not body:
        return None, body
    try:
        payload: Any = json.loads(body)
    except ValueError:
        logger.error("reviewer_response_not_json")
        return 502, json.dumps({"detail": "Masked response unavailable"}).encode()
    masked = reviewer_service.mask_payload(payload, context.mask_dictionary())
    return None, json.dumps(masked, ensure_ascii=False, separators=(",", ":")).encode()


class ReviewerMaskMiddleware:
    """Pure ASGI: buffer and mask the body of every reviewer request's response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: Message | None = None
        chunks: list[bytes] = []

        async def wrapped(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                state = scope.get("state")
                context = state.get(STATE_KEY) if isinstance(state, dict) else None
                if not isinstance(context, ReviewerContext):
                    await send(message)
                    return
                if not context.mask_enabled:
                    # P64 (D73 Q1/Q2): Juli's own sandbox shop is shown as it is -- and
                    # streamed as it is (D73.4: the run's SSE events), never buffered.
                    await send(message)
                    return
                start = message
                return
            if message["type"] == "http.response.body" and start is not None:
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                context = scope["state"][STATE_KEY]
                override, body = masked_body(context, b"".join(chunks))
                headers = _headers_without_length(list(start.get("headers", [])))
                headers.append((b"content-length", str(len(body)).encode()))
                if override is not None:
                    headers = [(k, v) for k, v in headers if k.lower() != b"content-type"]
                    headers.append((b"content-type", b"application/json"))
                await send(
                    {
                        **start,
                        "status": override or start["status"],
                        "headers": headers,
                    }
                )
                await send({"type": "http.response.body", "body": body, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, wrapped)


def install(app: FastAPI) -> None:
    """Bind the gate and add the mask middleware (``create_app``)."""
    bind_reviewer_gate(reviewer_gate)
    app.add_middleware(ReviewerMaskMiddleware)


__all__ = [
    "ALLOWED_ENDPOINTS",
    "ANALYTICS_READ_ENDPOINTS",
    "CLOSED_ROUTES",
    "HELD_ROUTES",
    "JULI_PIN_ENDPOINTS",
    "JULI_PIN_WRITE_ENDPOINTS",
    "JULI_STATUS_ENDPOINT",
    "LIVE_PIN_ENDPOINTS",
    "LIVE_PIN_ROUTES",
    "LIVE_PIN_WRITE_ENDPOINTS",
    "SAMPLE_AUDITED_ENDPOINTS",
    "SANDBOX_ONLY_ENDPOINTS",
    "SANDBOX_RULE_ENDPOINTS",
    "SANDBOX_RUN_ENDPOINTS",
    "admit_juli_pin",
    "audit_reviewer_confirmation",
    "audit_reviewer_run_action",
    "endpoint_key",
    "STATE_KEY",
    "ReviewerContext",
    "ReviewerShopOption",
    "reviewer_shop_options",
    "deny",
    "require_sandbox_pin",
    "ReviewerMaskMiddleware",
    "enter_reviewer_shop",
    "install",
    "is_allowed",
    "juli_pin_admitted",
    "live_pin_reviewer",
    "refuse_llm_quota",
    "refuse_queued_draft",
    "reviewer_context",
    "reviewer_gate",
    "reviewer_item_id",
    "reviewer_started_run",
]
