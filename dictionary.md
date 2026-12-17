# Copy dictionary — EN → VI

Sole English-to-Vietnamese catalog for Juli seller-facing UI, reports, and copy-layer
output. Voice, address form, money/date rules, and governance live in
[`docs/product/design/design-context.md`](docs/product/design/design-context.md).
Agents look up Vietnamese here before writing user-visible copy. If a needed string is
missing, draft per Design context, then add a keyed entry here in the same change
([ADR-028](docs/adr/028-vietnamese-copy-dictionary-and-design-context.md)).

## Keywords

**`decisions.recommendation`**
- EN: Recommendation
- VI: Đề xuất
- _Avoid_: Gợi ý hành động, Thẻ AI, Khuyến nghị
- Definition: Seller-facing envelope wrapping workflow, reasoning, and impact.

**`decisions.approve`**
- EN: Approve
- VI: Phê duyệt
- _Avoid_: Đồng ý, Chấp thuận, Xác nhận
- Definition: Authorizes a recommendation to enter its workflow. On screen the button reads "Duyệt" (D31.8 V10); this row stays "Phê duyệt" because the released agent prompts v1–v3 pin it (ADR-072: released prompts are immutable) — switch it with the next prompt version.

**`decisions.reject`**
- EN: Reject
- VI: Từ chối
- _Avoid_: Bỏ qua, Huỷ
- Definition: Removes a recommendation.

**`decisions.expand`**
- EN: Expand
- VI: Mở rộng
- _Avoid_: Xem xét, Chi tiết AI
- Definition: Reveals a recommendation's reasoning and details in place.

**`decisions.card.see_more`**
- EN: See more
- VI: Xem thêm
- _Avoid_: Mở rộng, Chi tiết AI, Xem chi tiết
- Definition: The list card's third action (issue #1916, v3 draft) — opens the recommendation's detail beside the list (the list narrows, the detail takes the remainder; never an overlay or a modal). Hides itself while its card's detail is open; Duyệt and Từ chối stay on the card.

**`decisions.detail.title`**
- EN: Recommendation detail
- VI: Chi tiết đề xuất
- _Avoid_: Thông tin thêm, Chi tiết AI
- Definition: Accessible name of the region "Xem thêm" opens beside the list (issue #1916) — carries the recommendation's signal, reasoning, evidence, eligibility, known limits, and risks.

**`decisions.detail.back`**
- EN: Back
- VI: Quay lại
- _Avoid_: Trở về, Đóng, Thoát
- Definition: Restores the full-width recommendation grid from the beside-the-list detail (issue #1916, rendered "← Quay lại") and returns focus to the card that opened it. Distinct from any review-page control: the plan review deliberately has no "Quay lại" button.

**`review.compare.current`**
- EN: Live on your shop
- VI: Đang bán trên shop của bạn
- _Avoid_: Phiên bản cũ, Hiện trạng, Bản gốc
- Definition: Column label over the current-listing side of the review page's before/after (issue #1916, ADR-055 item 8 surface) — names the seller's live listing explicitly so they never infer which column is theirs.

**`review.compare.proposed`**
- EN: Juli proposes
- VI: Juli đề xuất
- _Avoid_: Phiên bản mới, Bản nháp, Sau khi thay đổi
- Definition: Column label over the proposed side of the review page's before/after (issue #1916). What approval — through the two-step consent gate — would submit; nothing changes until the gate's own confirm.

**`nav.home`**
- EN: Home
- VI: Trang chủ
- _Avoid_: Bảng điều khiển, Báo cáo hôm nay
- Definition: The sparse two-card launchpad.

**`nav.decisions`**
- EN: Decisions
- VI: Quyết định
- _Avoid_: Hành động, Khuyến nghị
- Definition: The recommendation and execution hub — where you review Juli's proposals, approve or decline them, and watch them run. Restored by owner decision D21 (fast track, 2026-10-08), overriding #1910's interim name "Quyết định", which is now retired as the tab's name (the ordinary noun "hành động" stays). Runtime constant `ACTIONS_DESTINATION_LABEL` in `apps/demo/src/lib/destination-copy.ts` (shared by the nav and the run header's back control); keep them byte-identical.

**`decisions.tab.recommendations`**
- EN: Recommendations (sub-tab)
- VI: Đề xuất
- _Avoid_: Được đề xuất, Khuyến nghị
- Definition: Ranked recommendations awaiting a seller decision.

**`decisions.tab.in_progress`**
- EN: In Progress (sub-tab)
- VI: Đang thực hiện
- _Avoid_: Đang xử lý
- Definition: Approved decisions in `needs_input`, `executing`, or `completed`.

**`nav.analytics`**
- EN: Analytics
- VI: Phân tích
- _Avoid_: Bảng điều khiển
- Definition: The destination for KPI, metric, comparison, and forecast reporting.

**`analytics.main_kpi`**
- EN: Main KPI
- VI: KPI chính
- _Avoid_: KPI nổi bật, Chỉ số chính
- Definition: The representative KPI marked `(main)` for one visual-layer category.

**`analytics.unavailable`**
- EN: Unavailable
- VI: Chưa khả dụng
- _Avoid_: Không có dữ liệu (when source missing)
- Definition: A visible KPI whose required source is not connected or legally available; never implies zero.

**`analytics.data_source`**
- EN: Data source
- VI: Nguồn dữ liệu
- _Avoid_: Dữ liệu hệ thống (unnamed)

**`analytics.last_updated`**
- EN: Last updated
- VI: Cập nhật lần cuối
- _Avoid_: raw ISO timestamps
- Definition: The freshness timestamp for available KPI data.

**`analytics.compare_previous_period`**
- EN: Compare previous period
- VI: So sánh kỳ trước
- _Avoid_: So với trước
- Definition: Hero-only control that overlays the equivalent prior period.

**`analytics.trend.rising`**
- EN: Rising trend
- VI: xu hướng tăng
- Definition: Raw upward movement of a charted series, in the chart's screen-reader text equivalent. States what the data did, never whether it is good.

**`analytics.trend.falling`**
- EN: Falling trend
- VI: xu hướng giảm
- Definition: Raw downward movement of a charted series, in the chart's screen-reader text equivalent.

**`analytics.trend.stable`**
- EN: Stable trend
- VI: xu hướng ổn định
- Definition: A flat charted series, in the chart's screen-reader text equivalent. Never used for a series that moved.

**`analytics.trend.favorable`**
- EN: Positive (movement toward the KPI's goal)
- VI: tích cực
- _Avoid_: tốt (vague), tăng trưởng (implies rising — a favorable move can be a fall)
- Definition: Goal-aware qualifier appended to a rising/falling trend phrase when the movement runs toward the KPI's goal direction, e.g. "xu hướng giảm — tích cực" for falling cancellations. Status: needs_review.

**`analytics.trend.adverse`**
- EN: Needs attention (movement against the KPI's goal)
- VI: cần chú ý
- _Avoid_: xấu, tiêu cực (alarmist)
- Definition: Goal-aware qualifier appended to a rising/falling trend phrase when the movement runs against the KPI's goal direction, e.g. "xu hướng tăng — cần chú ý" for rising cancellations. Echoes `common.attention_needed`. Status: needs_review.

**`nav.settings`**
- EN: Settings
- VI: Cài đặt
- _Avoid_: Mẫu quy trình as primary destination
- Definition: The destination that owns workflow templates and thresholds.

**`settings.workflow_templates`**
- EN: Workflow templates
- VI: Mẫu quy trình
- _Avoid_: Cài đặt nâng cao as its name
- Definition: Workflow configuration within Settings.

**`settings.thresholds`**
- EN: Thresholds
- VI: Ngưỡng
- _Avoid_: Quy tắc tự động when no automation exists
- Definition: Trigger and tolerance configuration within Settings.

**`empty.settings.sign_in_required`**
- EN: Workflow templates and thresholds require Sign-in. You can still explore Juli with sample data.
- VI: Mẫu quy trình và ngưỡng yêu cầu Sign-in. Bạn vẫn có thể khám phá Juli bằng dữ liệu mẫu.
- _Avoid_: Đăng nhập để tiếp tục (when Sign-in is not yet available)
- Definition: Honest visitor placeholder on the Settings destination.

**`empty.settings.workflow_detail.sign_in_required`**
- EN: Editing workflow templates requires Sign-in. You can still explore Juli with sample data.
- VI: Chỉnh sửa mẫu quy trình yêu cầu Sign-in. Bạn vẫn có thể khám phá Juli bằng dữ liệu mẫu.
- Definition: Honest visitor placeholder on a Settings workflow detail route.

**`common.juli_assistance`**
- EN: Juli assistance
- VI: Gợi ý từ Juli
- _Avoid_: Lời khuyên AI, Tab Juli
- Definition: Contextual explanation tied to the active surface.

**`decisions.estimated_impact`**
- EN: Estimated impact
- VI: Tác động dự kiến
- _Avoid_: Kết quả dự kiến, Lợi ích
- Definition: Projected business value of a recommendation.

**`decisions.reasoning`**
- EN: Reasoning
- VI: Lý do đề xuất
- _Avoid_: Giải thích, Phân tích AI
- Definition: The expandable explanation for a recommendation.

**`decisions.seller_reason`**
- EN: Seller reason
- VI: Lý do nên làm
- _Avoid_: Giải thích AI, Phân tích hệ thống
- Definition: One concise benefit-led line on a recommendation card surface.

**`decisions.status.needs_input`**
- EN: Needs input
- VI: Cần thêm thông tin
- Definition: Approval exists but a required seller value or external prerequisite is missing.

**`decisions.status.executing`**
- EN: Executing
- VI: Đang thực hiện
- Definition: An action is queued/running or the workflow is waiting for an authoritative webhook/external event.

**`decisions.status.completed`**
- EN: Completed
- VI: Hoàn tất
- Definition: Terminal success or terminal handled outcome.

**`decisions.status.waiting`**
- EN: Waiting
- VI: Đang chờ

**`analytics.range.7_days`**
- EN: 7 days
- VI: 7 ngày

**`analytics.range.30_days`**
- EN: 30 days
- VI: 30 ngày

**`analytics.range.90_days`**
- EN: 90 days
- VI: 90 ngày

**`impact.provenance.synthetic`**
- EN: Illustrative figure
- VI: Số liệu minh hoạ
- _Avoid_: Số liệu demo
- Definition: Provenance marker rendered beside any impact figure whose `impact_readings.series_source` is `synthetic` (issue #1958; ADR-099 decision 2). Shown with a leading ◆ glyph. The marker follows the reading's own column value — never the entry mode or a client-side guess — so a real computation over invented series is structurally incapable of being mistaken for a measured one. "Số liệu demo" is avoided as developer vocabulary in front of a seller. The "minh hoạ" spelling follows the approved v3 draft verbatim.

**`impact.provenance.unprovenanced`**
- EN: Figure source not recorded — not shown as a real measurement
- VI: Chưa rõ nguồn số liệu, không hiển thị như số đo thực
- _Avoid_: Số liệu tạm thời
- Definition: Fail-closed state for an impact reading that arrives without a valid `series_source` (issue #1958 AC3). The figure itself is withheld and this copy stands where the number would have been — the view layer never reintroduces the `measured` default the column deliberately refuses. "Số liệu tạm thời" is avoided because it implies the figure will firm up on its own; the honest state is that provenance was never declared.

**`common.attention_needed`**
- EN: Needs attention
- VI: Cần chú ý

**`common.undo`**
- EN: Undo
- VI: Hoàn tác

**`common.retry`**
- EN: Retry
- VI: Thử lại

**`common.close_explanation`**
- EN: Close explanation
- VI: Đóng giải thích

**`home.cta.decisions`**
- EN: View recommendations
- VI: Xem đề xuất
- _Avoid_: Mở trang (identical CTA on sibling cards)
- Definition: Home launcher CTA for the Decisions destination — every launcher card gets its own verb-phrase CTA.

**`home.cta.analytics`**
- EN: View analytics
- VI: Xem phân tích
- _Avoid_: Mở trang (identical CTA on sibling cards)
- Definition: Home launcher CTA for the Analytics destination.

**`loading.recommendations`**
- EN: Loading recommendations…
- VI: Đang tải đề xuất…
- _Avoid_: Đang tải… (says nothing about what is loading)
- Definition: Loading fallback on the Decisions destination.

**`analytics.hero_lead`**
- EN: Your shop is currently at
- VI: Shop của bạn hiện đạt
- Definition: Lead-in sentence fragment above the hero KPI value, narrating the number instead of displaying it bare. The formatted value completes the sentence.

**`analytics.pack.unknown`**
- EN: Pack unknown
- VI: Chưa rõ hệ số gói
- _Avoid_: Mặc định 1 (presents a guess as a fact), Không xác định
- Definition: Label on a product's cost when an order line's variation could not be resolved (SKU shared by different packs, or no catalogue variation). The cost still counts one item per unit and does not change; show the label only, no caption.

**`analytics.back_to_gmv`**
- EN: Back to GMV (TikTok)
- VI: Về GMV (TikTok)
- _Avoid_: Xem GMV (TikTok) ("Xem" is reserved for launcher/view CTAs; "Về" signals returning to a safe known place)
- Definition: Recovery link on the invalid-KPI deep-link state.

**`forms.show_password`**
- EN: Show password
- VI: Hiện mật khẩu

**`forms.hide_password`**
- EN: Hide password
- VI: Ẩn mật khẩu

**`demo.try`**
- EN: Look around with sample data, no account needed →
- VI: Xem thử với dữ liệu mẫu, không cần tài khoản →
- _Formerly_: "Dùng thử Demo" (the two-door landing, retired by P34-F / D44.5)
- Definition: The auth screen's text link under the column — the sessionless, dataless client-replay entry (ADR-094 decision 1, PUI-DESIGN §1). Mints no session, calls no `/v1/*` route.

**`demo.mode.replay`**
- EN: Sample data (replay mode indicator)
- VI: Dữ liệu mẫu
- _Avoid_: Mock (developer vocabulary in front of a seller)
- Definition: `DemoShell`'s header mode-switcher label (issue #1907) for the replay/mock state, consistent with `demo.try`'s own "dữ liệu mẫu" wording.

**`auth.google`**
- EN: Sign in with Google
- VI: Đăng nhập với Google
- Definition: The shop-avatar menu's sign-in item for a signed-out sample visitor. On the auth screen (P34-F) the same link reads "Tiếp tục với Google" (`auth.screen`). The landing's other entry — Supabase Auth (Google provider) to a real, distinct identity, then the connect-shop screen (ADR-094 decision 3).

**`auth.connect_shop`**
- EN: Connect a shop (screen, shop menu) · Connect TikTok Shop (the TikTok button)
- VI: Kết nối shop · Kết nối TikTok Shop
- Definition: The screen a signed-in seller reaches after Google sign-in ("Kết nối shop", owner #104: it offers TikTok Shop and Shopee; the shop menu reads "Kết nối shop" with no shop, "Đổi shop" with one), and "Kết nối TikTok Shop" is the label of the control that starts the real TikTok handshake. Live from issue #1970: the button calls `GET /v1/auth/tiktok/start`, which mints a signed state naming the signed-in seller, and sends the browser to TikTok Partner Center's consent screen. Until #1970 it was a deliberately inert control beside an honest "chưa thực hiện thao tác nào" disclaimer; that disclaimer is retired with the wiring, because keeping it would now be the dishonest option.

**`auth.connect_shop.redirecting`**
- EN: Taking you to TikTok…
- VI: Đang chuyển bạn tới TikTok…
- _Avoid_: Đang xử lý (says nothing about where the seller is about to land)
- Definition: Transient state between the seller pressing `auth.connect_shop` and the browser leaving for Partner Center (issue #1970). Names the destination, because the next thing the seller sees is a TikTok-branded page and an unexplained hand-off reads as a phishing redirect.

**`auth.connect_shop.failed`**
- EN: Could not start the TikTok connection. Please try again.
- VI: Không thể bắt đầu kết nối TikTok. Vui lòng thử lại.
- Definition: Shown when `GET /v1/auth/tiktok/start` does not return an authorize URL (issue #1970) — the seller stays on the page with the control still usable. Never falls back to a hand-built TikTok URL: the authorize URL is only trustworthy with the server-signed state in it.

**`auth.connect_tiktok_ads`**
- EN: Connect TikTok ads
- VI: Kết nối quảng cáo TikTok
- Definition: R0-tiktok-ads (ADR-125): the seller's control beside `auth.connect_shop` that starts the TikTok Business advertiser handshake (`GET /v1/auth/tiktok/business/start`, a signed state naming the seller and the shop). Read-only: Juli only reads ad spend; it never changes a campaign.

**`auth.connect_tiktok_ads.connected`**
- EN: TikTok ads connected
- VI: Đã kết nối quảng cáo TikTok
- Definition: The control's resting label once `GET /v1/tiktok-ads/status` answers `connected`.

**`auth.connect_tiktok_ads.reconnect`**
- EN: Reconnect
- VI: Kết nối lại
- Definition: The control's label when the status is `needs_reauth` (TikTok rejected the token; owner Q153) or `error`; pressing it starts the same handshake again.

**`auth.connect_tiktok_ads.failed`**
- EN: Could not connect. Please try again.
- VI: Chưa kết nối được. Vui lòng thử lại.
- Definition: Shown when the start route returns no authorize URL; the control stays usable.

**`ops.shop.tiktok_ads_status`**
- EN: TikTok ads: Connected · Not connected · Needs reconnecting · Connection error
- VI: Quảng cáo TikTok: Đã kết nối · Chưa kết nối · Cần kết nối lại · Lỗi kết nối
- Definition: The Ops shop page's read-only line (no action) from `GET /v1/ops/shops/{id}/tiktok-ads`, followed by " · Đồng bộ gần nhất {day}" (EN: "· Last synced {day}") when a day is stored (D473).

**`auth.trial_signup`**
- EN: Try Juli free for 3 months
- VI: Dùng thử Juli miễn phí 3 tháng
- Definition: h1 of the demo auth screen when opened with `/?dang-ky=dung-thu` — the self-connect path from the "Tự kết nối shop ngay" button on app-juli.com's trial thank-you page (`/dang-ky`, P33-F; D43 additions). Since P34-F (D44.5) the trial variant is the same layout as sign-in, copy only: Google "Đăng ký bằng Google", email "Gửi mã đăng ký"; the OTP view adds the eyebrow "Dùng thử miễn phí 3 tháng", legend "Mã đăng ký" and "Xác nhận và tạo tài khoản". Under the column: "Đã có tài khoản? Đăng nhập" (back to sign-in). The same flows sign an existing seller in.

**`auth.trial_signup.body`**
- EN: No payment card needed. After 3 months, from 500,000 VND/month.
- VI: Không cần thẻ thanh toán. Sau 3 tháng, từ 500.000đ/tháng.
- Definition: Sub-line under `auth.trial_signup`. "No payment card" is literal: Juli has no payment integration (terms are granted by contract in Ops, D28.4/D28.5). Revisit when payments ship.

**`auth.screen`** (P34-F, D44.5 — the demo's sign-in / sign-up screen, no app shell; spec `fasttrack/design/p34/Auth.dc.html`; code `apps/demo/src/lib/auth-screen-copy.ts`)
- Above the h1 (D47.6, amends D44.5; plain and trial variants): an outline pill, one link to the partner view, "Đối tác thẩm định? Đăng nhập bằng tài khoản đối tác →" (EN: Partner reviewer? Sign in with a partner account →); lead "Đối tác thẩm định?" muted, action "Đăng nhập bằng tài khoản đối tác" pink. Same target as the footer link.
- h1 "Đăng nhập vào Juli"; sub "Chưa có tài khoản? Juli tự tạo cho bạn ở bước này." (EN: Sign in to Juli / No account yet? Juli creates one for you at this step.)
- The only filled button: "Tiếp tục với Google" (EN: Continue with Google) — `auth.google` on this screen.
- Divider "hoặc dùng email"; field label "Email", placeholder "ten@shopcuaban.vn"; outline button "Gửi mã đăng nhập" (EN: Send sign-in code); pending "Đang gửi mã…"; locked "Gửi mã sau {n} giây".
- Under the column: "Xem thử với dữ liệu mẫu, không cần tài khoản →" (EN: Look around with sample data, no account needed →) enters the sample demo (`demo.try`); "Mới dùng Juli? Dùng thử miễn phí 3 tháng" switches to the trial variant.
- OTP view: h1 "Nhập mã 6 chữ số"; "Juli đã gửi mã tới {masked email}. Nhập mã bên dưới, hoặc bấm nút đăng nhập trong email."; legend "Mã đăng nhập", boxes "Số 1"…"Số 6"; filled button "Xác nhận" (pending "Đang xác nhận…"); "Nhập đủ 6 chữ số trong email."; "← Đổi email"; "Gửi lại mã" / "Gửi lại mã sau {n} giây"; on a wrong/expired code the alert offers "Gửi mã mới"; success "Đăng nhập thành công. Đang chuyển tới Kết nối shop…".
- Partner view (the top pill or the footer link "Tài khoản đối tác"): eyebrow "Tài khoản đối tác", h1 "Đăng nhập bằng mật khẩu", sub "Dành cho đối tác và đơn vị thẩm định được Juli cấp tài khoản. Người bán đăng nhập bằng Google hoặc email.", back "← Quay lại đăng nhập cho người bán".
- Right panel (desktop, label "Juli làm gì"): eyebrow "Sau khi kết nối TikTok Shop"; "Juli chỉ ra luồng và sản phẩm đang kéo GMV xuống, kèm một thay đổi cụ thể để bạn duyệt."; shot alt "Thẻ đề xuất của Juli: Mặt nạ đất sét 100g, CTOR 5,4 % lên 5,9 %", caption "Ví dụ thẻ đề xuất"; proof lines "Kết nối chính thức qua TikTok Shop Open API" · "Chỉ thực hiện khi bạn duyệt" · "Miễn phí 3 tháng".
- Logo label "Juli AI, về trang chủ app-juli.com"; footer "Tài khoản đối tác" · "Điều khoản" · "Chính sách bảo mật" · "© 2026 Công ty TNHH Công Nghệ Juli AI".

**`auth.consent`**
- EN: By continuing, you agree to Juli's Terms of Service and Privacy Policy.
- VI: Bằng việc tiếp tục, bạn đồng ý với Điều khoản dịch vụ và Chính sách bảo mật của Juli.
- Definition: Under the email form on the auth screen ("tiếp tục" since P34-F: one screen signs in and signs up). Both links go to app-juli.com (Google OAuth policy).

**`auth.google.unavailable`**
- EN: Sign in with Google is not available in this environment.
- VI: Đăng nhập với Google chưa sẵn sàng trong môi trường này.
- _Avoid_: Google chưa được cấu hình (dev-facing "cấu hình" tells the seller nothing they can act on)
- Definition: Visible copy rendered beneath the disabled `auth.google` door when `NEXT_PUBLIC_SUPABASE_URL`/`NEXT_PUBLIC_SUPABASE_ANON_KEY` are absent at build time (issue #1905) — the honest-disabled state stays real and lives in visible text, not only in `aria-label`.

**`auth.email`**
- EN: Sign in with email
- VI: Đăng nhập bằng email
- Definition: The sign-in door's second option beside `auth.google` (AC-9.1): Supabase Auth email OTP. Since P34-F (D44.5) the auth screen's second option under "hoặc dùng email": the seller enters an email, presses "Gửi mã đăng nhập", types the code in 6 boxes (paste fills all and submits; `auth.screen` OTP view); the same email's magic link lands on `/auth/callback`. Same session and connect-shop screen as Google. Also the shop-avatar menu item (→ `/auth/email`).

**`auth.email.sent`**
- EN: Sent a 6-digit code to {email}. Enter it below, or press the sign-in button in the email.
- VI: Đã gửi mã 6 chữ số tới {email}. Nhập mã bên dưới, hoặc bấm nút đăng nhập trong email.
- Definition: Shown after `POST /auth/v1/otp` succeeds. Names the address (never the code).

**`auth.email.resend`**
- EN: Resend code / Resend code in {n} seconds
- VI: Gửi lại mã / Gửi lại mã sau {n} giây
- Definition: Locked for 60 s after each send (Supabase's own per-address floor), or for the wait GoTrue names on a rate limit; "Gửi mã sau {n} giây" on the email step.

**`auth.email.invalid_email`**
- EN: That email address is not in a valid format. Example: ten@shopcuaban.vn
- VI: Email chưa đúng định dạng. Ví dụ: ten@shopcuaban.vn
- Definition: Client-side shape check, or GoTrue `email_address_invalid` / `validation_failed`. No request is sent for a malformed address.

**`auth.email.invalid_code`**
- EN: The code is wrong or has expired. Check it, or send a new code.
- VI: Mã không đúng hoặc đã hết hạn. Kiểm tra lại, hoặc gửi mã mới.
- _Avoid_: echoing the typed code, or GoTrue's English "Token has expired or is invalid"
- Definition: GoTrue `otp_expired` (403) on `/auth/v1/verify`. The code field is cleared.

**`auth.email.rate_limited`**
- EN: You have requested this too many times. Please wait a moment and try again.
- VI: Bạn đã yêu cầu quá nhiều lần. Vui lòng đợi một lát rồi thử lại.
- Definition: Any 429 / `over_email_send_rate_limit` / `over_request_rate_limit`. Supabase's built-in SMTP allows only a few emails per hour per project, so this is a real seller-facing state until custom SMTP is set.

**`auth.email.network`**
- EN: Could not reach the sign-in server. Check your connection and try again.
- VI: Không kết nối được tới máy chủ đăng nhập. Kiểm tra mạng rồi thử lại.

**`auth.email.failed`**
- EN: Email sign-in did not succeed. Please try again.
- VI: Đăng nhập bằng email không thành công. Vui lòng thử lại.
- Definition: Any other GoTrue failure.

**`auth.email.unavailable`**
- EN: Sign in with email is not available in this environment.
- VI: Đăng nhập bằng email chưa sẵn sàng trong môi trường này.
- Definition: The email door's twin of `auth.google.unavailable` (Supabase env absent at build), also used for GoTrue `otp_disabled` / `email_provider_disabled` / `signup_disabled`.

**`auth.email.link_expired`**
- EN: The sign-in link has expired or was already used. Please request a new email sign-in code.
- VI: Liên kết đăng nhập đã hết hạn hoặc đã được dùng. Vui lòng gửi lại mã đăng nhập bằng email.
- Definition: `/auth/callback` reached with `error_code=otp_expired` (hash or query) from a magic link.

**`auth.password`**
- EN: Sign in with password / Partner account (sign in with password)
- VI: Đăng nhập bằng mật khẩu / Tài khoản đối tác (đăng nhập bằng mật khẩu)
- _Avoid_: "Đăng ký", "Quên mật khẩu" (there is no password sign-up or reset — accounts are created by the Juli team)
- Definition: Fast track P32-A (D42): e-mail + password for the partner trial accounts the Juli team creates (e.g. Shopee's ISV reviewer, who cannot receive our OTP). Since P34-F (D44.5) its own view of the auth screen on `/auth/email` (`#doi-tac`), opened from the pill above the heading "Đối tác thẩm định? Đăng nhập bằng tài khoản đối tác →" (D47.6) or the footer link "Tài khoản đối tác" (from `/` both navigate there); see `auth.screen`. GoTrue password grant, then `GET /v1/reviewer/me`; a reviewer lands on Trang chủ with the reference shop. Help line: `auth.screen` partner sub.

**`auth.password.wrong`**
- EN: Wrong email or password.
- VI: Sai email hoặc mật khẩu.
- Definition: GoTrue `invalid_credentials` (or legacy `invalid_grant`). The password field is cleared.

**`auth.password.revoked`**
- EN: This trial account has been revoked. Please contact Juli.
- VI: Tài khoản đối tác này đã bị thu hồi. Vui lòng liên hệ Juli.
- Definition: GoTrue `user_banned` (the revoke command bans the user), or the API's `X-Juli-Reviewer-Denied: revoked`.

**`auth.password.expired`**
- EN: This trial account has expired. Please contact Juli to extend it.
- VI: Tài khoản đối tác này đã hết hạn. Vui lòng liên hệ Juli để gia hạn.
- Definition: The API's `X-Juli-Reviewer-Denied: expired` (default lifetime 30 days); the session is cleared.

**`auth.password.not_trial`**
- EN: Password sign-in is only for partner trial accounts. Please sign in with Google or an email code.
- VI: Đăng nhập bằng mật khẩu chỉ dành cho tài khoản đối tác. Hãy đăng nhập bằng Google hoặc mã email.
- Definition: The password was right but `GET /v1/reviewer/me` says the account is not a reviewer (or is unknown to Juli); signed out again.

**`auth.password.rate_limited`** / **`auth.password.network`** / **`auth.password.failed`** / **`auth.password.unavailable`**
- VI: Bạn đã thử quá nhiều lần. Vui lòng đợi một lát rồi thử lại. / Không kết nối được tới máy chủ đăng nhập. Kiểm tra mạng rồi thử lại. / Đăng nhập không thành công. Vui lòng thử lại. / Đăng nhập bằng mật khẩu chưa sẵn sàng trong môi trường này.
- EN: Too many attempts, wait and retry. / Could not reach the sign-in server. / Sign-in did not succeed. / Password sign-in is not available in this environment.

**`reviewer.banner`**
- EN: Partner account · real shop data with names hidden · view only, approvals are simulated
- VI: Tài khoản đối tác · dữ liệu shop thật đã ẩn tên · chỉ xem, duyệt chỉ mô phỏng
- Definition: P32-A (AC-32.7): the persistent strip on every page of a partner trial account (also the run-focus layout), followed by "Đối tác {Platform} · Hết hạn {dd/mm/yyyy}" (`reviewer.expires`).

**`reviewer.banner_sample`**
- EN: Partner account · actions are simulated only
- VI: Tài khoản đối tác · thao tác chỉ mô phỏng
- Definition: P32-D (D42 amendment, 2026-10-15): `reviewer.banner` when no reference shop is pinned (`GET /v1/reviewer/me` → `shop: null`): the reviewer sees the sample shop "Cửa hàng Mẫu Hoa Mai" (P11/P13, bundled, no network), not a masked real shop. Same placement and suffix as `reviewer.banner`.

**`reviewer.read_only_title`**
- EN: Partner account: actions are simulated only
- VI: Tài khoản đối tác: thao tác chỉ mô phỏng
- Definition: Tooltip of every disabled write control in a partner trial account pinned to a real shop (Từ chối, Hoàn tác, Quy tắc, Sửa…). Only a card's "Duyệt" stays enabled, and it runs `reviewer.simulated`. P32-E: not used in the sample shop, where nothing is read-only.

**`reviewer.simulated`**
- EN: Simulation
- VI: Mô phỏng
- Definition: Label of the simulated Duyệt → Thực thi screen: "Đã duyệt (mô phỏng)", then "Thực thi (mô phỏng)" (`reviewer.execute`) shows "Thay đổi Juli sẽ gửi" — operation, product (masked), each field before → after (columns "Mục" / "Trước" / "Sau") — and one line, `reviewer.simulation_note`. P41 (D47.7): this label is the screen's single "simulation" disclaimer; no endpoint, method or operation name is shown (the API response still carries `request`). P32-E (D42 amendment 2): in the sample shop also the label of every other simulated write — Quyết định's page notice (with `reviewer.sample_notice`), the Từ chối / Không thực hiện / Hoàn tác dialogs, Đo lường's `reviewer.fast_forward`, "Phân tích video" (with `reviewer.video_simulated`).

**`reviewer.simulated_settings`**
- EN: Simulation
- VI: Mô phỏng
- Definition: P32-E: label of the rules editor (Quyết định's "Sửa" and Cài đặt) for a partner trial account in the sample shop (#151: no trailing note). Rules are kept in the tab's in-memory sample store.

**`reviewer.simulation_note`**
- Retired. #151 (owner 30/11): no explanation lines on screen; the label alone.

**`reviewer.sample_notice`**
- Retired. #151 (owner 30/11): no explanation lines on screen; the label alone.

**`reviewer.continue_run`**
- EN: Follow the run (simulation) ›
- VI: Theo dõi lượt chạy (mô phỏng) ›
- Definition: P32-E: the simulation dialog's button after "Thực thi (mô phỏng)" in the sample shop: plays the card through the sample run (Đang thực hiện), in memory.

**`reviewer.fast_forward`**
- EN: Preview the measurement: Day 7 (simulation) / Day 14 (simulation)
- VI: Xem trước kết quả đo: Ngày 7 (mô phỏng) / Ngày 14 (mô phỏng)
- Definition: P32-E: Đo lường's control in the sample shop — moves every measured sample run to an invented day-7 reading or day-14 verdict ("Đạt"), so the reviewer sees both views on their own simulated results.

**`reviewer.video_simulated`**
- Retired. #151 (owner 30/11): no explanation lines on screen; the label alone.

**`reviewer.reset`**
- EN: Reset simulation
- VI: Đặt lại mô phỏng
- Definition: P32-E: button in `reviewer.banner_sample`: drops every simulated decision, run and rule of the session and shows the sample as it started.

**`reviewer.guide`**
- EN: PARTNER REVIEWER GUIDE — "See Juli's live TikTok Shop integration in 8 steps" (phone: "Read a real shop, then write to a sandbox"); parts "Part 1 · A real seller's shop (read-only)" / "Part 2 · A TikTok sandbox shop (real writes)" / "Part 3 · Measure and undo" (phone tabs Read / Write / Check); progress "{n} of 8 done"; collapsed pill "Reviewer guide · {n}/8"; buttons "Continue with step {n}", "Done: you have seen read and write", "Start over"; icon buttons "Collapse the guide" / "Close the guide".
- VI: (none — the guide is English, for the partner reviewer; the app names inside it are quoted verbatim: "Trang chủ", "Phân tích", "Quyết định › Đề xuất", "Duyệt", "Chuyển sang Shop sandbox TikTok", "Đồng bộ ngay", "Kết nối TikTok Shop", "Đo lường", "Hoàn tác")
- Definition: P77 (fast track): the onboarding panel shown only to a partner reviewer account (never a seller), in `lib/reviewer/guide-copy.ts`. Opens on the first visit; "×" collapses it to the pill, the pill reopens it, Esc collapses it; open state and step progress are kept per user id in localStorage (works without storage). The 8 steps tick on their own (Trang chủ / Phân tích on the masked shop, Quyết định › Đề xuất or Duyệt on the masked shop, the shop switch, "Đồng bộ ngay", a sandbox run with a TikTok-confirmed write, Quyết định › Đo lường on the sandbox shop, starting a Hoàn tác) and by hand. No word "demo" anywhere in it.

**`reviewer.switch_shop`**
- EN: Switch to {shop} — "{masked name} · view only" / "TikTok sandbox shop · real writes"
- VI: Chuyển sang {shop} — "{tên đã ẩn} · chỉ xem" / "Shop sandbox TikTok · ghi thật"
- Definition: P74-A (D77): the shop menu's entry to the reviewer's other pinned shop. The masked shop (client shop A, the default) is read-only with the simulated Duyệt / Thực thi; Juli's sandbox shop writes for real (D73). Shown only with two or more pins. The masked shop's name is "Shop TikTok (ẩn danh)" (never "Demo …").

**`reviewer.banner_sample_shop`**
- EN: Partner account · Sample data
- VI: Tài khoản đối tác · Dữ liệu mẫu
- Definition: P100 S2-B, S2-G: `reviewer.banner` on the synthetic Shopee sample shop (pin mode `sample`): names are synthetic, so nothing is hidden. S2-G (owner Option A): the reviewer's Duyệt, Kế hoạch, what-if, Bỏ qua, Đã làm, Tự tạo "Chọn" and Loại trừ are real writes to Juli's own rows of that shop; nothing goes to Shopee (no fill job, no Connector, no platform call, no LLM). The shop menu names it "Shop Shopee Dữ liệu mẫu". Never "demo".

**`reviewer.sample_switch_shop`**
- EN: Switch shop
- VI: Đổi shop
- Definition: P100 S2-C: the sample shop's avatar menu holds only this entry (to the other pin, the TikTok sandbox) and "Đăng xuất"; no Cài đặt.

**`reviewer.simulated_shopee`**
- EN: Simulation
- VI: Mô phỏng
- Definition: P100 S2-F: `label` of the simulated Shopee Duyệt (`services/reviewer/simulation.py` `SHOPEE_SIMULATED_LABEL`): an approve-shaped answer, nothing written, one audit row. S2-G: the sample shop takes the REAL approve instead; the simulation is kept only as the fail-closed answer for a pin that is not the sample shop (the gate does not admit the route there today).

**`reviewer.sample_llm_off`**
- EN: Not available with sample data
- VI: Chưa dùng được với dữ liệu mẫu
- Definition: P100 S2-F: the 403 `sample_llm_off` detail when a sample-shop reviewer asks Tự tạo for live drafts (title, cover, description): no live LLM / vision call without a reviewer cap. S2-D brings pre-generated titles and <= 1 live regenerate per product.

**`reviewer.guide_sample`**
- EN: title "See Juli in 8 steps: a sample shop, then a live sandbox" (phone: "Try a sample shop, then write to a sandbox"); intro "Part 1 is a sample Shopee shop with generated data: approvals and plans are saved in Juli, nothing is sent to Shopee. Part 2 writes real changes to a TikTok Shop sandbox shop through the Open API."; parts "Part 1 · A sample Shopee shop (sample data)" / "Part 2 · A TikTok sandbox shop (real writes)" / "Part 3 · Measure and undo" (tabs Read / Write / Check); steps 1-4 "Tổng quan: GMV, orders and traffic" — "A sample Shopee shop with 30 days of generated data. Every name and number is sample data." / "Phân tích: where GMV is lost" — "Traffic sources and products, each broken down by product." / "Quyết định: approve a recommendation" — "Press “Duyệt” on any card: it moves to “Thực hiện”. Saved in Juli only, nothing is sent to Shopee." / "Switch to the sandbox shop" — "Open the shop menu at the top left and choose “Đổi shop”." (phone: "Tổng quan: GMV and orders" — "Sample Shopee shop, 30 days of generated data." / "Phân tích: where GMV is lost" — "By traffic source and by product." / "Quyết định: approve a card" — "Saved in Juli only, nothing is sent to Shopee." / "Switch to the sandbox shop" — "Shop menu › “Đổi shop”.")
- VI: (none — the guide is English, P77; the app names inside it are quoted verbatim: "Tổng quan", "Phân tích", "Quyết định › Đề xuất", "Duyệt", "Thực hiện", "Đổi shop")
- Definition: P100 S2-F, S2-G: `reviewer.guide` when the active pin is the sample shop (`lib/reviewer/guide-copy.ts` `guideCopy(true)`). S2-G (owner, 2026-11-11 late): back to English like the rest of P77's guide; the app stays Vietnamese. Part 1 never says "real seller's shop", "names and ids hidden" or "Shop TikTok", never "demo". Steps 5-8 (the TikTok sandbox) keep the P77 copy; the step ids and ticks are the same.

## Phrases

**`home.tagline`**
- EN: Decide fast, understand your shop.
- VI: Quyết định nhanh, hiểu rõ shop.
- _Avoid_: Bạn muốn làm gì tiếp theo? (a preference question on a tool whose pitch is decisiveness)
- Definition: Home H1 — declarative tagline stating the product promise, not a question.

**`home.intro`**
- EN: The two places you need: recommendations awaiting approval, and the full picture of your shop.
- VI: Hai nơi bạn cần: đề xuất đang chờ duyệt, và bức tranh toàn cảnh shop.
- Definition: Home intro orienting the seller to the two launcher cards below it.

**`decisions.intro`**
- EN: These are recommendations Juli found for your shop, based on your latest sales data — you review, adjust, then decide whether to approve.
- VI: Đây là đề xuất Juli tìm thấy cho shop của bạn, dựa trên dữ liệu bán hàng gần nhất — bạn xem, chỉnh, rồi quyết định duyệt hay không.
- Definition: Decisions intro making human-in-the-loop explicit — the seller approves, nothing acts on their behalf.

**`error.kpi_not_found.body`**
- EN: This KPI was not found. The link may have changed or no longer exists.
- VI: Không tìm thấy KPI này. Đường dẫn có thể đã đổi hoặc không còn tồn tại.
- _Avoid_: Juli giữ nguyên URL để bạn hiểu lỗi này (implementation reasoning leaking into user copy)
- Definition: Body of the invalid-KPI deep-link state — what happened in user terms, recovery via `analytics.back_to_gmv`.

**`error.otp_incorrect`**
- EN: OTP code is incorrect. Please try again.
- VI: Mã OTP không đúng. Vui lòng thử lại.

**`empty.decisions.waiting_data`** — **RETIRED (ADR-103, was ADR-098 d.6).** Do not use in new
work. The 24-hour promise is replaced by the onboarding's live three-step read list, whose steps
turn done on real job completion. Kept here only so the key resolves until its last call site goes.
- EN: ~~Juli is collecting your shop data; first recommendations within 24h.~~
- VI: ~~Juli đang thu thập dữ liệu shop của bạn. Đề xuất đầu tiên sẽ xuất hiện trong vòng 24 giờ.~~

**`toast.decision.approved`**
- EN: Recommendation approved.
- VI: Đã duyệt đề xuất.

**`error.login.wrong_password`**
- EN: Wrong email or password. Please try again.
- VI: Sai email hoặc mật khẩu. Vui lòng thử lại.

**`error.login.account_not_found`**
- EN: No account found with this email.
- VI: Không tìm thấy tài khoản với email này.

**`error.network`**
- EN: Cannot connect. Please check your network and try again.
- VI: Không thể kết nối. Vui lòng kiểm tra mạng và thử lại.

**`empty.decisions.in_progress_filtered`**
- EN: No decisions are currently in progress.
- VI: Chưa có quyết định nào đang thực hiện.

**`analytics.primary_question`**
- EN: What is happening in my shop?
- VI: Điều gì đang xảy ra trong shop của tôi?

**`popover.unavailable_kpi.trigger`**
- EN: Why is [KPI] unavailable?
- VI: Vì sao [KPI] chưa khả dụng?

**`popover.unavailable_kpi.heading`**
- EN: [KPI] unavailable
- VI: [KPI] chưa khả dụng

**`landing.nav.features`**
- EN: Features
- VI: Tính năng
- Definition: Landing header/footer anchor to the feature showcase section.

**`landing.nav.solutions`**
- EN: Solutions
- VI: Giải pháp
- Definition: Landing header/footer anchor to the market-comparison section.

**`landing.nav.contact`**
- EN: Contact
- VI: Liên hệ
- Definition: Landing header anchor to the footer contact block.

**`landing.cta.try_demo`**
- EN: Try the Demo
- VI: Dùng thử Demo
- _Avoid_: Đăng ký (the Demo is the primary CTA; registration is not)
- Definition: Header CTA — always links to the Demo in Mock mode.

**`landing.cta.experience_demo`**
- EN: Experience the Demo
- VI: Trải nghiệm Demo
- Definition: Hero primary CTA into the Demo.

**`landing.cta.explore_features`**
- EN: Explore features
- VI: Tìm hiểu tính năng
- Definition: Hero secondary CTA — in-page anchor, not a Demo link.

**`landing.cta.see_juli_work`**
- EN: See Juli work in the Demo
- VI: Xem Juli làm việc trong Demo
- Definition: Comparison-section CTA into the Demo.

**`landing.cta.experience_now`**
- EN: Experience it now
- VI: Trải nghiệm ngay
- Definition: Feature-showcase CTA into the Demo.

**`landing.curiosity.heading`**
- EN: How is your shop doing?
- VI: Shop của bạn đang vận hành thế nào?
- Definition: Curiosity CTA heading — a question the Demo answers on sample data.

**`landing.cta.discover_performance`**
- EN: Discover your shop's performance
- VI: Khám phá hiệu suất shop của bạn
- Definition: Curiosity CTA button into the Demo.

**`landing.footer.tagline`**
- EN: The AI assistant for TikTok Shop sellers
- VI: Trợ lý AI cho người bán TikTok Shop
- Definition: Footer brand tagline under the logo lockup.

**`landing.footer.privacy`**
- EN: Privacy Policy
- VI: Chính sách bảo mật
- Definition: Footer legal link to `/privacy` (issue #1971), required before the Google OAuth consent screen can be published (ADR-094 decision 3).

**`landing.footer.terms`**
- EN: Terms of Service
- VI: Điều khoản dịch vụ
- Definition: Footer legal link to `/terms` (issue #1971), required before the Google OAuth consent screen can be published (ADR-094 decision 3).

**`landing.hero.consent_note`**
- EN: By signing in, you agree to Juli's Terms of Service and Privacy Policy.
- VI: Bằng việc đăng nhập, bạn đồng ý với Điều khoản dịch vụ và Chính sách bảo mật của Juli.
- Definition: Small print under the hero's "Đăng nhập / Đăng ký" CTA (issue #1971), linking `/terms` and `/privacy` from the landing's own sign-in surface. The Google door itself lives in `apps/demo` (`demo-landing.tsx`, out of scope for #1971); this is the linked pair the landing app owns.

**`legal.privacy.title`**
- EN: Privacy Policy
- VI: Chính sách bảo mật
- Definition: `/privacy` page H1 (issue #1971).

**`legal.terms.title`**
- EN: Terms of Service
- VI: Điều khoản dịch vụ
- Definition: `/terms` page H1 (issue #1971).

**`legal.eyebrow`**
- EN: Legal
- VI: Pháp lý
- Definition: Shared eyebrow label above the H1 on `/privacy` and `/terms` (issue #1971).

**`run.awaiting_you`**
- EN: Waiting for you
- VI: Đang chờ bạn
- Definition: Run ledger section heading (PUI-DESIGN.md §4) for `waiting_approval` runs, pinned to the top.

**`run.status.running`**
- EN: Running
- VI: Đang chạy
- Definition: Run ledger section heading and status chip for `queued`/`running` runs.

**`run.status.queued`**
- EN: Queued
- VI: Trong hàng đợi
- Definition: Status chip for a `queued` run with zero events yet — visible because the ledger reads the polled list, not the event stream.

**`run.section.finished`**
- EN: Finished
- VI: Hoàn tất
- Definition: Run ledger section heading for the four terminal `status` values, labelled per their honest `stop_reason`.

**`run.workflow.optimize_product`**
- EN: Optimize product
- VI: Tối ưu sản phẩm
- _Avoid_: optimize_product (the internal `workflow_key`), Tối ưu hóa, Chạy quy trình
- Definition: The run page header's workflow title (PUI-DESIGN.md §2 header row, issue #1910) — the seller-facing name of the workflow the run is executing, shown above the stepper. Runtime constant `RUN_WORKFLOW_TITLE` in `apps/demo/src/lib/run-surface/stage-copy.ts`; keep them byte-identical.

**`run.back_to_actions`**
- EN: Decisions
- VI: Quyết định
- _Avoid_: Quay lại, Trở về
- Definition: The run page header's back control (issue #1910, owner amendment 2026-09-14), returning you to the Quyết định tab. Reads the destination tab's owner-decided name — the control tells you where you land, never a bare "back" and never a raw route path like /decisions. Runtime constant `RUN_HEADER_BACK_LABEL` in `apps/demo/src/lib/run-surface/stage-copy.ts`; keep them byte-identical.

**`run.ledger.back_to_actions`**
- EN: Back to Decisions
- VI: Về Quyết định
- _Avoid_: Về Hành động
- Definition: The recovery link on the run ledger's empty/not-found states and on the per-run not-found placeholder — one phrase shared by all four call sites. Distinct from `run.back_to_actions`, which is the run header's back control and carries the bare tab name. Runtime constant `RUN_LEDGER_BACK_TO_DECISIONS` in `apps/demo/src/lib/run-ledger/copy.ts`, composed from `ACTIONS_DESTINATION_LABEL`; keep them byte-identical. Added by issue #1959, which found the constant's docblock citing a `run.back_to_decisions` key this file never carried.

**`run.expiry`**
- EN: Offer valid for {time}
- VI: Đề xuất còn hiệu lực {time}
- Definition: Expiry countdown on a `waiting_approval` run's card, driven by the server-carried `decision_summary.expires_at`.

**`run.declined_note`**
- EN: You chose not to change the price
- VI: Bạn đã chọn không thay đổi giá
- Definition: `completed_after_decline` terminal-state explanation (`stop_reason=confirmation_declined`) — a choice, not a failure.

**`run.worker_lost`**
- EN: Juli hit a problem while executing
- VI: Juli gặp sự cố khi thực hiện
- Definition: `worker_lost` terminal-state label/explanation (`stop_reason=worker_lost`) — named honestly, never dressed as another outcome.

**`run.terminal.cancelled`**
- EN: Cancelled
- VI: Đã hủy
- Definition: `cancelled` terminal-state label (`stop_reason=cancelled_by_seller`).

**`run.terminal.expired`**
- EN: Expired
- VI: Đã hết hạn
- Definition: `expired` terminal-state label (`stop_reason=confirmation_expired`) — distinct from `cancelled`, even though both map to `WorkflowRunStatus.CANCELLED` server-side.

**`run.terminal.timed_out`**
- EN: Timed out
- VI: Quá thời gian
- Definition: `timed_out` terminal-state label (`stop_reason` ∈ `wall_clock_timeout`, `iteration_cap_exceeded`).

**`run.terminal.failed`**
- EN: Failed
- VI: Thất bại
- Definition: `failed` terminal-state label for the remaining failure-class `stop_reason` values, with a seller-terms explanation, never a raw internal reason.

**`run.no_retry`**
- EN: Want to make a new change? Go back to Actions to approve a new recommendation.
- VI: Muốn thực hiện thay đổi mới? Hãy quay lại Quyết định để duyệt đề xuất mới.
- _Avoid_: Hành động
- Definition: Explanation on every failed/cancelled/expired/timed-out/worker_lost run's card — no retry-in-place control exists; a new run needs a new approval. Names the destination tab, so it resolves from `ACTIONS_DESTINATION_LABEL` rather than repeating the label (issue #1959); "Hành động" is the tab's retired interim name (D21).

**`run.reconnecting`**
- EN: Reconnecting
- VI: Đang kết nối lại
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §8) inline status when the event stream drops mid-run — a stream error, never a run error; the run keeps executing server-side while this shows.

**`run.stage.back`**
- EN: Review
- VI: Xem lại
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2 footer) back-navigation control — steps to the previous frozen stage.

**`run.stage.continue`**
- EN: Continue
- VI: Tiếp
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2 footer) forward control — returns to the live edge in one action from any frozen stage.

**`run.stage.status.frozen`**
- EN: Completed
- VI: Đã hoàn tất
- Definition: Staged run view stepper node accessible status for a past, revisitable stage (issue #1316).

**`run.stage.status.active`**
- EN: In progress
- VI: Đang diễn ra
- Definition: Staged run view stepper node accessible status for the live-edge stage (issue #1316).

**`run.stage.status.locked`**
- EN: Not yet unlocked
- VI: Chưa mở khoá
- Definition: Staged run view stepper node accessible status for a stage beyond the live edge — unreachable by click, keyboard, or URL (issue #1316).

**`run.product_binding.label`**
- EN: Product being processed
- VI: Sản phẩm đang xử lý
- Definition: Label preceding the bound product's name on the staged run view (issue #1316) — visible from the first stage, well before the Đề xuất confirmation (ADR-082 decision 5's disclosure).

**`run.tool_action.get_product_information`**
- EN: Viewing product information
- VI: Xem thông tin sản phẩm
- Definition: Staged run view (issue #1316) seller-facing label for the `get_product_information` tool call — never the raw tool name, which `SELLER_COPY_BANNED_PATTERNS` forbids.

**`run.tool_action.get_seo_keywords`**
- EN: Finding SEO keywords
- VI: Tìm từ khoá SEO
- Definition: Staged run view (issue #1316) seller-facing label for the `get_seo_keywords` tool call.

**`run.tool_action.update_product_listing`**
- EN: Updating product information
- VI: Cập nhật thông tin sản phẩm
- Definition: Staged run view (issue #1316) seller-facing label for the `update_product_listing` tool call.

**`run.tool_action.upload_staged_image`**
- EN: Uploading product image
- VI: Tải ảnh sản phẩm
- Definition: Staged run view (issue #1316) seller-facing label for the `upload_staged_image` tool call.

**`run.tool_action.fallback`**
- EN: Processing
- VI: Đang xử lý
- Definition: Staged run view (issue #1316) fallback label for an unrecognized tool call — honest and generic, never the raw tool name.

**`run.confirm_option`**
- EN: Confirm this option
- VI: Xác nhận phương án này
- Definition: The Đề xuất option picker's armed CTA (issue #1317, PUI-DESIGN.md §3/§7) -- disabled until an option is selected, so no single click authorizes a mutation.

**`run.decline_option`**
- EN: Don't apply
- VI: Không thực hiện
- Definition: The Đề xuất option picker's decline control (issue #1317, PUI-DESIGN.md §3/§7) -- always reachable, never gated behind selecting an option or hidden behind the confirm CTA. A choice, not a failure exit.

**`run.option_picker.heading`**
- EN: Juli proposes {count} option(s):
- VI: Juli đề xuất {count} phương án:
- Definition: Heading above the Đề xuất option cards (issue #1317, PUI-DESIGN.md §3), generic across the N=1 (binary confirm) and N=3 cases -- `{count}` is `options.length`, never a literal.

**`run.decline_outcome`**
- EN: Juli finishes without changing anything, and the analysis is kept.
- VI: Juli sẽ hoàn tất mà không thay đổi gì, và phần phân tích được giữ lại.
- Definition: Renders immediately once a decline decision is accepted (issue #1317, PUI-DESIGN.md §3) -- states the real outcome. A choice, never an error state.

**`run.option_picker.expired`**
- EN: This offer has expired.
- VI: Đề xuất đã hết hiệu lực.
- Definition: Đề xuất option picker (issue #1317) -- shown once the server-carried `expires_at` has passed; input is disabled from this point, driven by the server's own deadline, never a client timer.

**`run.confirmation_rejected.already_decided`**
- EN: This offer has already been decided.
- VI: Đề xuất này đã được quyết định trước đó.
- Definition: `confirmation_already_decided` rejection (issue #1317) -- a distinct, honest condition, never a generic failure message.

**`run.confirmation_rejected.not_awaiting`**
- EN: This run is no longer awaiting a confirmation.
- VI: Luồng thực hiện này không còn chờ xác nhận.
- Definition: `run_not_awaiting_confirmation` rejection (issue #1317).

**`run.confirmation_rejected.fingerprint_mismatch`**
- EN: This offer changed since you last saw it; go back to Actions to see the latest.
- VI: Đề xuất đã thay đổi kể từ khi bạn xem; hãy quay lại Quyết định để xem đề xuất mới nhất.
- _Avoid_: Hành động
- Definition: `params_sha_mismatch` rejection (issue #1317) -- the change the seller saw is not the change that would run; refused rather than silently substituted. Names the destination tab, so it resolves from `ACTIONS_DESTINATION_LABEL` (issue #1959).

**`run.confirmation_rejected.generic`**
- EN: This option could not be confirmed.
- VI: Không thể xác nhận lựa chọn này.
- Definition: Fallback for a rejected-confirmation `error_code` this surface has no dedicated copy for yet (issue #1317) -- still names the fact honestly, never a spinner-forever or silent retry.

**`run.option_field.price`**
- EN: Price
- VI: Giá
- Definition: Seller-facing label for a `proposed_change.price` field on an option card's diff (issue #1317) -- never the raw JSON key.

**`run.option_field.title`**
- EN: Title
- VI: Tiêu đề
- Definition: Seller-facing label for a `proposed_change.title` field on an option card's diff (issue #1317).

**`run.option_field.fallback`**
- EN: Proposed change
- VI: Thay đổi được đề xuất
- _Avoid_: raw proposed_change JSON keys
- Definition: Generic seller-facing label for a `proposed_change` key that `run.option_field.*` has no dedicated entry for yet (issue #1908, W6-FIX). Replaces `describeOptionField`'s previous raw-key fallback (`apps/demo/src/lib/run-surface/option-diff.ts`) — an English snake_case identifier such as `attach_staged_image` reached a Vietnamese seller on both the Đề xuất option cards and the Cập nhật proposed-change list. Same precedent as `run.tool_action.fallback`: generic and still honest, never the internal identifier.

**`run.option_picker.submitting`**
- EN: Sending your choice…
- VI: Đang gửi lựa chọn của bạn…
- Definition: Transient status while the confirmation POST is in flight (issue #1317) -- cards and both CTAs disable to prevent a double submission.

**`run.option_picker.rationale_fallback`**
- EN: Juli proposes this change for your product.
- VI: Juli đề xuất thay đổi này cho sản phẩm của bạn.
- _Avoid_: rendering an English rationale verbatim
- Definition: Rendered in place of an option's payload `rationale` when the option picker's guard rejects it (issue #1908, W6-FIX) — a rationale carrying a snake_case identifier or carrying no Vietnamese diacritic is a leaked internal string, not seller Vietnamese. Defence in depth at the last surface before a seller reads the text, deliberately independent of the source-side `ToolSpec.seller_rationale_vi` fix (#1904). Claims only that Juli proposes the change — never a reason the UI cannot know.

**`run.running_body_fallback`**
- EN: Juli is working on this product.
- VI: Juli đang xử lý sản phẩm này.
- Definition: Run ledger (issue #1318) "Đang chạy" card body before the first narration line arrives; reused verbatim (never re-authored) as the staged run view's (issue #1316) Phân tích stage fallback (`lib/run-surface/stage-copy.ts`'s `RUN_STAGE_ANALYZING_FALLBACK`) -- one string, one meaning, on both surfaces. Landed by issue #1321: referenced by a code comment on both surfaces since #1316/#1318 but missing from this file until now.

**`run.stage.name.phan_tich`**
- EN: Analysis
- VI: Phân tích
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 1 stepper/heading label. Landed by issue #1321.

**`run.stage.name.thong_tin_san_pham`**
- EN: Product info
- VI: Thông tin sản phẩm
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 2 stepper/heading label. Landed by issue #1321.

**`run.stage.name.seo`**
- EN: SEO
- VI: SEO
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 3 stepper/heading label. Landed by issue #1321.

**`run.stage.name.de_xuat`**
- EN: Proposal
- VI: Đề xuất
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 4 stepper/heading label -- reuses `decisions.recommendation`'s VI verbatim, per PUI-DESIGN.md §7's own footnote ("existing terms ... are reused, never renamed"). Landed by issue #1321.

**`run.stage.name.cap_nhat`**
- EN: Update
- VI: Cập nhật
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 5 stepper/heading label. Landed by issue #1321.

**`run.stage.name.hoan_tat`**
- EN: Complete
- VI: Hoàn tất
- Definition: Staged run view (issue #1316, PUI-DESIGN.md §2) stage 6 stepper/heading label -- reuses `run.section.finished`'s VI verbatim. Landed by issue #1321.

**`run.stage.empty.thong_tin_san_pham`**
- EN: No product info yet.
- VI: Chưa có thông tin sản phẩm.
- Definition: Staged run view (issue #1316) empty-state copy for stage 2 before its tool activity has produced anything. Landed by issue #1321.

**`run.stage.empty.seo`**
- EN: No SEO keyword step in this run.
- VI: Không có bước phân tích từ khoá SEO trong luồng này.
- Definition: Staged run view (issue #1316) empty-state copy for stage 3. Landed by issue #1321.

**`run.stage.empty.de_xuat`**
- EN: No proposal waiting yet.
- VI: Chưa có đề xuất nào đang chờ.
- Definition: Staged run view (issue #1316) empty-state copy for stage 4 before a `workflow.approval_required` event has arrived. Landed by issue #1321.

**`run.stage.empty.cap_nhat`**
- EN: No changes made yet.
- VI: Chưa có thay đổi nào được thực hiện.
- Definition: Staged run view (issue #1316) empty-state copy for stage 5. Landed by issue #1321.

**`run.stage.empty.hoan_tat`**
- EN: Waiting for the final result.
- VI: Đang chờ kết quả cuối cùng.
- Definition: Staged run view (issue #1316) empty-state copy for stage 6 before a terminal event has arrived. Landed by issue #1321.

**`run.terminal.completed.body`**
- EN: Juli finished and applied the approved change.
- VI: Juli đã hoàn tất và áp dụng thay đổi được duyệt.
- Definition: `completed` terminal-state explanation (run ledger #1318 and the staged run view's Hoàn tất stage, #1316 -- one shared table, `lib/run-ledger/copy.ts`'s `RUN_TERMINAL_STATE_COPY`). Landed by issue #1321.

**`run.terminal.cancelled.body`**
- EN: You cancelled this run before it finished.
- VI: Bạn đã hủy luồng này trước khi hoàn tất.
- Definition: `cancelled` terminal-state explanation, same shared table as above. Landed by issue #1321.

**`run.terminal.expired.body`**
- EN: The offer expired before you confirmed.
- VI: Đề xuất đã hết hạn trước khi bạn xác nhận.
- Definition: `expired` terminal-state explanation, same shared table as above. Landed by issue #1321.

**`run.terminal.timed_out.body`**
- EN: The run took too long and Juli stopped.
- VI: Luồng mất quá nhiều thời gian và Juli đã dừng lại.
- Definition: `timed_out` terminal-state explanation, same shared table as above. Landed by issue #1321.

**`run.terminal.failed.body`**
- EN: Something went wrong while Juli was executing; see Actions for details.
- VI: Đã xảy ra lỗi khi Juli thực hiện; hãy xem lại tại Quyết định.
- _Avoid_: Hành động
- Definition: `failed` terminal-state explanation, same shared table as above. Landed by issue #1321; retargeted at the renamed tab by issue #1959, resolving from `ACTIONS_DESTINATION_LABEL`.

**`run.terminal.completed_after_decline.label`**
- EN: Complete — unchanged
- VI: Hoàn tất, không đổi
- Definition: `completed_after_decline` terminal-state chip label (same shared table as above) — distinct from the plain `completed` label so a declined-but-finished run is never dressed as a plain success. Landed by issue #1321.

**`run.terminal.worker_lost.label`**
- EN: Issue
- VI: Sự cố
- Definition: `worker_lost` terminal-state chip label (same shared table as above) — distinct, honest label alongside its already-dictionaried body (`run.worker_lost`). Landed by issue #1321.

**`run.terminal.unknown`**
- EN: Ended
- VI: Đã kết thúc
- Definition: Fallback label for a terminal `stop_reason` this table has no dedicated bucket for yet -- honest ("ended"), never one of the seven named outcomes it is not. Body: "Luồng đã kết thúc. Vui lòng xem lại tại Quyết định." ("The run has ended. Please review it in Actions."). Landed by issue #1321.

**`run.option_rationale.get_product_information`**
- EN: View this product's current listing details.
- VI: Xem thông tin hiện tại của sản phẩm này.
- _Avoid_: Get Product Information, Lấy thông tin sản phẩm
- Definition: `ToolSpec.seller_rationale_vi` for the `get_product_information` tool (issue #1904, W6-FIX) -- the Đề xuất option picker's per-option rationale, distinct from the tool's English, model-facing `description`.

**`run.option_rationale.get_product_diagnoses`**
- EN: See which issues TikTok has flagged on this product.
- VI: Xem TikTok đã chỉ ra vấn đề nào ở sản phẩm này.
- _Avoid_: Get Product Diagnoses, Lấy chẩn đoán sản phẩm
- Definition: `ToolSpec.seller_rationale_vi` for the `get_product_diagnoses` tool (AC-8.4, P8-G).

**`run.option_rationale.get_shop_identity`**
- EN: Confirm which TikTok shop Juli is working on.
- VI: Xác nhận shop TikTok mà Juli đang xử lý.
- _Avoid_: Get Shop Identity, Lấy danh tính shop
- Definition: `ToolSpec.seller_rationale_vi` for the read-only `get_shop_identity` tool (fast track P63, owner 2026-10-21) -- Get Authorized Shops with the run shop's own credential; never shows an id.

**`run.option_rationale.get_seo_keywords`**
- EN: Look up suggested SEO keywords for this product.
- VI: Tra cứu từ khoá SEO gợi ý cho sản phẩm này.
- _Avoid_: Get SEO Keywords, Lấy từ khoá SEO
- Definition: `ToolSpec.seller_rationale_vi` for the `get_seo_keywords` tool (issue #1904, W6-FIX).

**`run.option_rationale.check_product_status`**
- EN: Check this product's current status.
- VI: Kiểm tra trạng thái hiện tại của sản phẩm này.
- _Avoid_: Check Product Status
- Definition: `ToolSpec.seller_rationale_vi` for the `check_product_status` tool (issue #1904, W6-FIX).

**`run.option_rationale.inspect_product_image`**
- EN: Check whether this product's photo matches its listing copy.
- VI: Kiểm tra xem ảnh sản phẩm có khớp với nội dung mô tả không.
- _Avoid_: Inspect Product Image
- Definition: `ToolSpec.seller_rationale_vi` for the `inspect_product_image` tool (issue #1904, W6-FIX).

**`run.option_rationale.find_product_promotions`**
- EN: Check on TikTok the promotion you applied to this product.
- VI: Kiểm tra trên TikTok khuyến mãi bạn đã áp dụng cho sản phẩm này.
- _Avoid_: Find Product Promotions
- Definition: `ToolSpec.seller_rationale_vi` for the read-only `find_product_promotions` tool (fast track P10-B, contract §5) -- Juli never writes promotions (D13).

**`run.option_rationale.get_content_performance`**
- EN: Read this product's video or LIVE numbers.
- VI: Đọc số liệu video hoặc LIVE của sản phẩm này.
- _Avoid_: Get Content Performance
- Definition: `ToolSpec.seller_rationale_vi` for the read-only `get_content_performance` tool of a content run (fast track P14-E, contract `p14-content-cards.md` §2).

**`run.option_rationale.find_new_content`**
- EN: Look on TikTok for this product's new video or LIVE.
- VI: Tìm video hoặc phiên LIVE mới của sản phẩm này trên TikTok.
- _Avoid_: Find New Content
- Definition: `ToolSpec.seller_rationale_vi` for the read-only `find_new_content` tool of a content run (fast track P14-E) -- Juli never posts videos or opens LIVEs.

**`run.option_rationale.upload_product_image`**
- EN: Upload the staged image for this product; it is not applied yet.
- VI: Tải ảnh đã chuẩn bị lên cho sản phẩm này; ảnh chưa được áp dụng.
- _Avoid_: Upload Product Image
- Definition: `ToolSpec.seller_rationale_vi` for the `upload_product_image` tool (issue #1904, W6-FIX).

**`run.option_rationale.update_product_listing`**
- EN: Apply Juli's proposed title and description to this product's listing.
- VI: Áp dụng tiêu đề và mô tả Juli đã soạn cho sản phẩm này.
- _Avoid_: Update Product Listing, Apply agent-authored title/description
- Definition: `ToolSpec.seller_rationale_vi` for the `update_product_listing` tool (issue #1904, W6-FIX) -- the exact string that replaced the English `description` a seller was previously shown verbatim on the Đề xuất option picker (confirmed live in `run_confirmations` row for run `4e00d60e`).

**`run.option_rationale.update_product_price`**
- EN: Apply Juli's proposed new price to this product.
- VI: Áp dụng mức giá mới Juli đề xuất cho sản phẩm này.
- _Avoid_: Update Product Price
- Definition: `ToolSpec.seller_rationale_vi` for the `update_product_price` tool (issue #1904, W6-FIX).

**`run.option_rationale.conclude_without_changes`**
- EN: End this run without making any changes.
- VI: Kết thúc phiên xử lý này mà không thay đổi gì.
- _Avoid_: Conclude Without Changes
- Definition: `ToolSpec.seller_rationale_vi` for the `conclude_without_changes` terminal tool (issue #1904, W6-FIX) -- this tool is READ/AUTO and never reaches the option picker today, but every registered `ToolSpec` carries one so a future policy change cannot re-open the English-leak defect by omission.

**`run.option_rationale.get_category_candidates`**
- EN: Read the source product and the TikTok categories that fit it.
- VI: Đọc sản phẩm gốc và danh mục TikTok phù hợp.
- Definition: `ToolSpec.seller_rationale_vi` for the `get_category_candidates` tool (fast track P64, D73.3 -- the sandbox-only "Tạo sản phẩm" run).

**`run.option_rationale.check_listing_requirements`**
- EN: Check the chosen category's listing requirements.
- VI: Kiểm tra điều kiện đăng bán của danh mục đã chọn.
- Definition: `ToolSpec.seller_rationale_vi` for the `check_listing_requirements` tool (fast track P64, D73.3 -- the sandbox-only "Tạo sản phẩm" run).

**`run.option_rationale.create_product`**
- EN: Create a new product on TikTok with the title, description and category Juli proposes.
- VI: Tạo sản phẩm mới trên TikTok với tiêu đề, mô tả và danh mục Juli đề xuất.
- Definition: `ToolSpec.seller_rationale_vi` for the `create_product` tool (fast track P64, D73.3 -- the sandbox-only "Tạo sản phẩm" run).

**`run.option_rationale.get_promotion_candidates`**
- EN: Read the products and the promotions already running.
- VI: Đọc sản phẩm và khuyến mãi hiện có.
- Definition: `ToolSpec.seller_rationale_vi` for the `get_promotion_candidates` tool (fast track P65, D74 -- the sandbox-only "Tạo khuyến mãi" run).

**`run.option_rationale.check_promotion_eligibility`**
- EN: Check the promotion's conditions.
- VI: Kiểm tra điều kiện khuyến mãi.
- Definition: `ToolSpec.seller_rationale_vi` for the `check_promotion_eligibility` tool (fast track P65, D74 -- the sandbox-only "Tạo khuyến mãi" run).

**`run.option_rationale.create_product_discount`**
- EN: Create a product discount on TikTok for the products Juli proposes.
- VI: Tạo khuyến mãi giảm giá trên TikTok cho sản phẩm Juli đề xuất.
- Definition: `ToolSpec.seller_rationale_vi` for the `create_product_discount` tool (fast track P65, D74 -- the sandbox-only "Tạo khuyến mãi" run).

**`agent.narration.extension_grant`**
- EN: Continuing past the standard iteration limit: granting [extension_iterations] more iteration(s) (extension [granted] of [max]).
- VI: Đã đạt giới hạn số lượt thực hiện tiêu chuẩn, Juli gia hạn thêm [extension_iterations] lượt để hoàn tất công việc (lần gia hạn [granted]/[max]).
- Status: reviewed — mechanical gates (banned-pattern gate, dynamic-number tests) green, and the repo owner approved the Vietnamese register and tone on 2026-08-21, supplying the human voice review ADR-072/​#1071 requires for seller-facing copy. The reviewed wording renders "extension K of M" as the fraction `K/M` rather than translating the preposition, and carries no plural inflection because Vietnamese has none.
- Definition: `workflow.status` `phase_narration` (ADR-074 d.2) for one iteration-cap extension grant (`services/agent/narration_copy.py::extension_grant_phase_narration`, issue #1140). The one narration the agent runner produces today; every bracketed number is sourced from `TerminationPolicy`, never a literal.

**`agent.narration.coded_status.plan.title`**
- EN: Juli proposes editing the title.
- VI: Juli đề xuất sửa tiêu đề.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `plan_code=title`.

**`agent.narration.coded_status.plan.description`**
- EN: Juli proposes editing the description.
- VI: Juli đề xuất sửa mô tả.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `plan_code=description`.

**`agent.narration.coded_status.plan.title_and_description`**
- EN: Juli proposes editing the title and the description.
- VI: Juli đề xuất sửa tiêu đề và mô tả.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `plan_code=title_and_description`.

**`agent.narration.coded_status.plan.photos_needed`**
- EN: The product needs more photos; Juli does not edit the title or description.
- VI: Sản phẩm cần thêm ảnh; Juli không sửa tiêu đề hay mô tả.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `plan_code=photos_needed`.

**`agent.narration.coded_status.plan.nothing_to_change`**
- EN: Juli sees nothing to change on the product page.
- VI: Juli không thấy cần thay đổi gì ở trang sản phẩm.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `plan_code=nothing_to_change`; no reasons and no impact follow it.

**`agent.narration.coded_status.reasons`**
- EN: Reasoning: [labels] (and [n] more).
- VI: Lý do đề xuất: [nhãn] (và [n] điểm khác).
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. The run's flagged diagnosis codes, as `diagnosis_labels.py` labels (at most three named, the rest counted); reuses `decisions.reasoning`.

**`agent.narration.coded_status.impact.fixes_flagged_issues`**
- EN: Estimated impact: fixes the points above.
- VI: Tác động dự kiến: khắc phục các điểm đã nêu.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `impact_code=fixes_flagged_issues`; reuses `decisions.estimated_impact`.

**`agent.narration.coded_status.impact.easier_to_find`**
- EN: Estimated impact: the product is easier to find.
- VI: Tác động dự kiến: sản phẩm dễ được tìm thấy hơn.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `impact_code=easier_to_find`.

**`agent.narration.coded_status.impact.easier_to_read`**
- EN: Estimated impact: the product page is easier to read.
- VI: Tác động dự kiến: trang sản phẩm dễ đọc hơn.
- Status: draft — mechanical gates green (banned patterns, no Markdown or English, `tests/unit/test_p85_coded_narration.py`); register and tone await the owner's review.
- Definition: Part of the run panel's coded status line (fast track P85, D78.2; `services/agent/runner/coded_status_copy.py`), a `workflow.status` `phase_narration` Juli writes from the codes the model reports through `report_status` -- never model text. `impact_code=easier_to_read`.

**`decisions.signed_in.acting_shop`**
- EN: You are acting on: [shop name]
- VI: Bạn đang thao tác trên: [tên shop]
- Definition: The signed-in Decisions surface's shop-identity line (issue #1909, #1319's surviving criterion) — reuses the connect-shop screen's exact phrasing so a seller with more than one shop can always tell which shop the `X-Shop-Id` on every request belongs to.

**`decisions.signed_in.no_shop`**
- EN: You have not chosen the shop you are acting on. Open Connect a shop to choose one.
- VI: Bạn chưa chọn shop đang thao tác. Mở Kết nối shop để chọn shop.
- Definition: Signed-in Decisions state when a session exists but no acting shop is stored (issue #1909) — honest recovery pointing back at `auth.connect_shop`, never a silent default onto a shop the seller did not pick.

**`error.decisions.load_failed`**
- EN: Could not load recommendations for your shop. Please try again.
- VI: Không thể tải đề xuất cho shop của bạn. Vui lòng thử lại.
- _Avoid_: falling back to sample recommendations (a dead backend must never look healthy — #1320)
- Definition: Signed-in Decisions read failure (issue #1909) — rendered with a retry control; the anonymous branch's sample content is never substituted.

**`decisions.approve.confirm_title`**
- EN: Approve this recommendation?
- VI: Duyệt đề xuất này?
- Definition: Title of the signed-in approve consent dialog (issue #1909, two-step consent per #1317's pattern).

**`decisions.approve.confirm_body`**
- EN: Juli will start a real run on your shop. You can still review and confirm every change before it is applied.
- VI: Juli sẽ bắt đầu một luồng thực hiện thật trên shop của bạn. Bạn vẫn xem và xác nhận từng thay đổi trước khi áp dụng.
- Definition: Body of the signed-in approve consent dialog (issue #1909) — states honestly that this creates a real run (approve-is-run-creation, ADR-075 decision 1) while naming the surviving human-in-the-loop control.

**`error.approve.session_expired`**
- EN: Your sign-in session is no longer valid. Please sign in with Google again, then approve.
- VI: Phiên đăng nhập của bạn không còn hiệu lực. Vui lòng đăng nhập với Google lại, rồi duyệt.
- Definition: Signed-in approve 401 (issue #1909) — the token was rejected; recovery is a fresh sign-in, never a retry loop and never fixture content.

**`error.approve.not_found`**
- EN: This recommendation no longer exists or does not belong to the shop you are acting on.
- VI: Đề xuất này không còn tồn tại hoặc không thuộc shop bạn đang thao tác.
- Definition: Signed-in approve 404 (issue #1909) — the server never distinguishes unknown from cross-tenant (no existence oracle), so neither does this copy.

**`error.approve.conflict`**
- EN: This recommendation was already handled, or another run is in progress for this product. Check the In Progress tab.
- VI: Đề xuất này đã được xử lý, hoặc sản phẩm đang có luồng khác chạy. Hãy kiểm tra tab Đang thực hiện.
- Definition: Signed-in approve 409 (issue #1909) — covers a double-approve, a card already flipped, or a concurrent active run for the derived product; recovery points at the run ledger.

**`error.approve.generic`**
- EN: Could not approve this recommendation right now (error [status]). Please try again.
- VI: Chưa thể duyệt đề xuất này lúc này (lỗi [status]). Vui lòng thử lại.
- Definition: Signed-in approve fallback for any other non-2xx (issue #1909) — names the fact and the raw status honestly; never a spinner-forever, never a fabricated run id.

**`error.approve.daily_cap`**
- EN: [cap] [products|promotions] were created on TikTok in the last 24 hours (the review account's limit); try again at [HH:MM dd/mm].
- VI: Đã tạo [cap] [sản phẩm|khuyến mãi] trên TikTok trong 24 giờ qua (giới hạn của tài khoản đánh giá); thử lại lúc [HH:MM dd/mm].
- Definition: Approve 429 `create_product_daily_cap` / `create_promotion_daily_cap` (fast track P66, D13) — only TikTok-confirmed writes count (D14); the time is the server's `retry_at` in Vietnam time.

**`error.approve.rate_limited`**
- EN: You approved too many cards in a short time. Please try again in a few minutes.
- VI: Bạn đã duyệt quá nhiều thẻ trong thời gian ngắn. Vui lòng thử lại sau ít phút.
- Definition: Approve 429 from the per-shop approve rate limit (P66, D13).

**`error.approve.sandbox_only`**
- EN: This account may only act on Juli's sandbox shop. Juli writes nothing to this shop.
- VI: Tài khoản này chỉ được thao tác trên shop sandbox của Juli. Juli không ghi gì lên shop này.
- Definition: Approve 403 (P66, D13).

**`error.approve.rule`** / **`error.approve.server`**
- VI: Đề xuất này không qua được quy tắc của shop. Hãy kiểm tra Quy tắc của bạn rồi duyệt lại. / Máy chủ Juli đang gặp sự cố nên chưa duyệt được. Vui lòng thử lại sau ít phút.
- Definition: Approve 422 without a Vietnamese server sentence, and 5xx (P66, D13).

**`run.no_proposal`**
- EN: No proposal
- VI: Không đề xuất
- Definition: Chip of a run Juli ended without proposing (`concluded_without_changes`, P66 D15); the panel shows the server's reason built from the run's facts, e.g. "Sản phẩm «…» đang có khuyến mãi giá đến dd/mm — TikTok không cho chồng hai khuyến mãi giá; Juli không tạo khuyến mãi mới."

**`measure.sandbox.written`**
- EN: Created the product · id [id] / Created a [n]% discount · id [id] / Edited the title and description · id [id] · TikTok confirmed at [HH:MM dd/mm/yyyy]
- VI: Đã tạo sản phẩm · mã [id] / Đã tạo khuyến mãi giảm [n]% · mã [id] / Đã sửa tiêu đề và mô tả · mã [id] · TikTok xác nhận lúc [HH:MM dd/mm/yyyy]
- Definition: Đo lường on the reviewer's sandbox shop (fast track P67, D75 Q2) lists every run whose TikTok write TikTok confirmed (ledger `succeeded`), with the TikTok id and the confirmation time; chip "Không đo · shop sandbox", greyed "Ngày 7 · không đo" / "Ngày 14 · không đo". Title: "Các lượt Juli đã ghi lên TikTok Shop". Sellers unchanged.

**`measure.sandbox.listing_quality.checked`**
- EN: After the edit (TikTok's check) at [HH:MM dd/mm/yyyy]: [issues] / TikTok reports no issues
- VI: Sau sửa (TikTok kiểm tra) lúc [HH:MM dd/mm/yyyy]: [lỗi] / TikTok không báo lỗi nào
- Definition: P76-5. Đo lường's third reading of a sandbox listing edit, between "Ngày 0" and "Bây giờ": TikTok's own diagnosis (`diagnose_optimize`) of the draft the seller confirmed, asked once right before Juli wrote it. Absent when TikTok could not be read then -- never a guessed count.

**`measure.sandbox.listing_quality.stale`**
- EN: [issue] (TikTok has not updated its diagnosis)
- VI: [lỗi] (TikTok chưa cập nhật chẩn đoán)
- _Avoid_: chưa cải thiện
- Definition: P76-5 (edge case D31). On the "Bây giờ" line, a title / description issue TikTok's live diagnosis still lists although TikTok's own check of the written draft cleared it: TikTok has not re-diagnosed the listing yet, which is not "no improvement". `diagnosis_labels.STALE_DIAGNOSIS_NOTE_VI`.

### Quyết định — P8-F (AC-8.7)

**`qd.tab.de_xuat`**
- EN: Recommendations
- VI: Đề xuất
- Definition: Quyết định sub-tab 1 (ADR-109 d.13).

**`qd.tab.dang_thuc_hien`**
- EN: In progress
- VI: Đang thực hiện
- Definition: Quyết định sub-tab 2: run timeline + Hàng chờ.

**`qd.tab.do_luong`**
- EN: Measurement
- VI: Đo lường
- Definition: Quyết định sub-tab 3: one row per executed run, day-7 questions.

**`qd.group.title`**
- EN: N cards to raise [metric] [stream]
- VI: [metric] [stream] · [N] thẻ
- Definition: Card group header (d.6); stream from channel_scope (Thẻ sản phẩm / (mọi kênh)).

**`qd.group.gmv`**
- EN: Expected GMV … /month · rule-based estimate
- VI: GMV dự kiến +[x]/tháng · ước tính theo quy tắc
- Definition: Σ recoverable GMV/day × 30 (D22); never a model output.

**`qd.batch.approve`**
- EN: Approve N cards
- VI: Duyệt [N] thẻ
- Definition: Approves the group's executable cards one after another (d.6).

**`qd.card.manual`**
- EN: You apply this in Seller Center
- VI: Bạn áp dụng trên Seller Center
- Definition: Price/promotion card (D13); excluded from the batch (d.10).

**`qd.bands.missing`**
- EN: Set the stability bands before running
- VI: Đặt ngưỡng giữ ổn định trước khi chạy
- Definition: d.11: blocks Duyệt N thẻ until a band is set.

**`qd.rules.title`**
- EN: Rules you set
- VI: Quy tắc do bạn đặt
- Definition: d.12 chips and editor heading.

**`qd.rules.set_by.team`**
- EN: Set by the Juli team
- VI: Đội ngũ Juli đặt
- Definition: set_by = team (operator phase).

**`qd.rules.set_by.seller`**
- EN: Set by you
- VI: Bạn đặt
- Definition: set_by = seller.

**`qd.rules.set_by.default`**
- EN: Default
- VI: Mặc định
- Definition: No value set; the backend default applies.

**`qd.rules.team_toggle`**
- EN: Fill in for the seller (Juli team)
- VI: Điền thay Seller (đội ngũ Juli)
- Definition: Editor toggle: saves carry set_by team.

**`qd.step.get_product_diagnoses`**
- EN: Read TikTok diagnoses
- VI: Đọc chẩn đoán TikTok
- Definition: Timeline step for tool get_product_diagnoses.

**`qd.step.get_shop_identity`**
- EN: Confirm the TikTok shop
- VI: Xác nhận shop TikTok
- Definition: Timeline step for tool get_shop_identity (fast track P63).

**`qd.step.get_product_information`**
- EN: Read product information
- VI: Đọc thông tin sản phẩm
- Definition: Timeline step.

**`qd.step.get_seo_keywords`**
- EN: Analyse keywords
- VI: Phân tích từ khoá
- Definition: Timeline step.

**`qd.step.inspect_product_image`**
- EN: Analyse product image
- VI: Phân tích ảnh sản phẩm
- Definition: Timeline step.

**`qd.step.consent`**
- EN: Confirm once
- VI: Xác nhận một lần
- Definition: workflow.approval_required; the two-step option picker renders inline.

**`qd.step.update_product_listing`**
- EN: Write to TikTok Shop
- VI: Ghi lên TikTok Shop
- Definition: Timeline step; a revert run says 'Khôi phục giá trị cũ trên TikTok Shop'.

**`qd.step.upload_product_image`**
- EN: Upload image to TikTok Shop
- VI: Tải ảnh lên TikTok Shop
- Definition: Timeline step.

**`qd.step.check_product_status`**
- EN: TikTok re-reviews the product page
- VI: TikTok duyệt lại trang sản phẩm
- Definition: Timeline step.

**`qd.step.terminal`**
- EN: Finish · schedule measurement
- VI: Kết thúc · đặt lịch đo
- Definition: workflow.completed with a write: 'Đo sơ bộ ngày dd/mm/yyyy (ngày 7), chốt ngày dd/mm/yyyy (ngày 14).' (D14).

**`qd.queue.title`**
- EN: Optimisation card queue
- VI: Hàng chờ
- Definition: GET runs list in the ledger's sections.

**`qd.revert`**
- EN: Undo
- VI: Hoàn tác
- Definition: Starts a revert run (same consent); refusals show the backend's Vietnamese sentence verbatim.

**`qd.keep_change`**
- EN: Keep the change
- VI: Giữ thay đổi
- Definition: Dismisses a day-7 'Hoàn tác?' question.

**`qd.measure.waiting`**
- EN: Waiting for 7 full days of data · measured on [date]
- VI: Đang chờ đủ 7 ngày dữ liệu · đo lúc [dd/mm/yyyy]
- Definition: Đo lường row before day 7; no invented numbers.

### Quyết định — P10-C (AC-10.3)

**`qd.card.status`**
- EN: Pending · In progress · Applied · Rejected · Expired
- VI: Chờ duyệt · Đang thực hiện · Đã áp dụng · Đã từ chối · Hết hạn
- Definition: Recommendation card status chip (ADR-109 Amendment 1 d.2).

**`qd.card.executor`**
- EN: Juli updates after you confirm · Juli uploads — needs your photo · You do it on Seller Center
- VI: Juli tự cập nhật sau khi bạn xác nhận · Juli tải lên — cần ảnh từ bạn · Bạn thực hiện trên Seller Center
- Definition: Who executes a lever (Levers.dc.html).

**`qd.reason.required`**
- EN: (pick one · required)
- VI: (chọn một · bắt buộc)
- Definition: Legend suffix of the Từ chối / Không thực hiện / Hoàn tác reason dialogs; reason labels in `lib/quyet-dinh/reasons.ts`.

**`qd.consent.edit`**
- EN: Edit the content before applying
- VI: ✎ Sửa nội dung trước khi áp dụng
- Definition: Opens the consent edit; Juli writes exactly the edited value (`edited_values`).

**`qd.manual.applied`**
- EN: I have applied it
- VI: Tôi đã áp dụng
- Definition: Seller Center checklist button; enabled once every step is ticked.
