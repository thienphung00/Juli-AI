# Juli / Shopee / TikTok Shop glossary (owner-confirmed meanings)

Every term here was misread by an agent at least once and then corrected by the owner (pipeline baseline 2026-W46, `/insights` 2026-11-16). **If a term in a brief isn't here, or seems to mean something else in context, ask before building.** Never build on a guessed meaning. When the owner corrects a term, add it here in the same PR.

The repo goals that every decision is scored against (G-SPEED, G-AUTO, G-NOBLOCK, G-REAL, G-LINKED, G-ONE-CALC) live in [`GOALS.md`](GOALS.md).

## Shop scope
| Term | Means | Not |
|---|---|---|
| **Shop** (level / view) | all products of the shop together, the whole shop. This is the default view. | the Shop tab |
| **Shop tab** (Trang shop) | one traffic surface inside Shopee: the shop's own page | the whole shop |
| **Tab cửa hàng** (TikTok) | TikTok's shop-tab surface (A-34 `shop_tab_performance`, stored under the `trang_shop` key). It overlaps the other TikTok sources, so it sits **outside the shop total**; TikTok gives no orders for it, so its đơn / CTOR / AOV are "—" (owner 2026-11-23, decision #7). | a source that adds into the total; Shopee's Trang shop |
| **Shop+** / **DVHT Shop+** | the same entity as the Shop (tab) surface. Ads on it land on the Shop tab. | a separate shop or a separate builder |
| **shop-level** | scoped to the whole shop | scoped to the Shop tab |
| **Sản phẩm** (level) | one product, picked with the product picker. There is no Shop+ at this level. | |

## Ads and traffic
| Term | Means |
|---|---|
| **Dịch vụ hiển thị Sản phẩm** (DVHT SP) | Shopee product ads (both GMV-max bidding modes). They land on **Thẻ sản phẩm**. It is part of the main ads builder, **not a separate builder**. |
| **Dịch vụ hiển thị Shop+** (DVHT Shop+) | Shopee shop ads (formerly "Quảng cáo cửa hàng"). They land on the Shop tab. |
| **Organic / TTLK / Quảng cáo** | the three traffic sources. TTLK = Tiếp thị liên kết (affiliate). TTLK has clicks and orders, no views. Organic = all sources minus "trong đó Quảng cáo". |
| **Thẻ sản phẩm** | the product-card surface. Tổng quan shows it separately from the Shop tab. |
| **One product, one ad campaign** (owner 2026-12-01) | on Shopee one product can be in only one ad campaign at a time. A new campaign for an advertised product therefore moves its ad money: only the new spend minus the product's current ad spend is extra. |
| **Two ad bases** | the traffic overview's "trong đó Quảng cáo" and the ads report are different numbers. Name each one where it's shown; **never add them together**. |
| **DVHT Livestream** (owner 2026-12-08, D366) | Shopee livestream ads (Seller Centre campaign type `live_stream_homepage`, objectives max view / max GMV). A third DVHT type beside DVHT Sản phẩm and DVHT Shop+; its spend is ads spend. |
| **Automatic shop-level campaign** (owner 2026-12-08, D367) | Shopee's automatic shop-wide ads campaign (`product_gms`), which reports per product. Its spend is ads spend, split per product. Not DVHT Shop+. |
| **Shop+ keyword** | one (campaign, keyword) row of a DVHT Shop+ manual campaign: bid, recommended price, state, and per-keyword impressions, clicks, cost, GMV, orders (dataset `ads_keyword_period`). |
| **All ads types add up, and every metric stays split** (owner 2026-12-08, D366) | ads spend = the sum of every ads type (DVHT Sản phẩm, DVHT Shop+, DVHT Livestream, automatic shop-level). Every ads metric is also kept per ads type and per campaign/product, so a strategy can target each one. Never store only the sum. |
| **Ads and Affiliate do not stack** (owner 2026-12-08, D365) | on Shopee one order counts for ONE channel, Quảng cáo or TTLK, never both; the shop never pays an ad cost and a commission on the same order. Never count one order's revenue or cost in both channels (metrics, profit, attribution). |

## Numbers
| Term | Means |
|---|---|
| **GMV (headline)** | Shopee: the Seller Centre shop total (a day without it: the order lines, M185). TikTok (D490, owner 2026-12-17): Juli's paid order lines (`paid_at` set, qty > 0, refund statuses out), a paid-then-cancelled order kept on its placed day (GMT+7); TikTok's analytics day GMV is not the headline. đơn and AOV follow the same basis. **Doanh thu thực** (net) sits beside it. There is one shop-GMV source per platform; screens must not compute their own. |
| **Profit ladder (decision #44, 24/11)** | Doanh thu thực → **Lợi nhuận gộp** (− giá vốn − đóng gói) → **Lợi nhuận đóng góp** (− phí sàn − vận chuyển ròng; before ads AND affiliate; the basis of every card, "organic contribution") → **Lợi nhuận ròng** (− QC − AFF − marketing khác; the shop/plan profit). Three margins, all ÷ doanh thu thực: **Biên gộp**, **Biên đóng góp** (cards), **Biên lợi nhuận** (plan, Tổng quan). Registry ids `gross_profit`, `contribution`, `profit`, `margin_gross`, `margin_contribution`, `margin`. Replaces the two-margin rule and "Lợi nhuận trước quảng cáo". |
| **Margin on a zero-revenue day** (B8-ladder-columns-live, batch 8) | every margin (`margin_gross`, `margin_contribution`, `margin`, stored `margin_profit`) is a ratio over `net_revenue_known`; a day with no known net revenue (no order, or only unknown-cost orders) has margin NULL (a dash), never 0 and never a borrowed figure (`safe_div` returns None on a zero denominator). Profit on such a day can still be a figure; only its margin is NULL. Intended. | margin 0 |
| **Δ lợi nhuận / Δ GMV** | totals for the whole period (the plan's or version's days), with "≈ …/ngày" as the secondary figure |
| **ROI** | Lợi nhuận ròng ÷ **Tổng chi phí** (`cost_total` = giá vốn + đóng gói + phí + vận chuyển + QC + AFF + Ưu đãi + khác), shown in points ("0,5"), **never as %** (decision #44, 24/11; replaces "÷ (QC + AFF)" of 2026-11-18). Chi phí marketing (QC + AFF + Ưu đãi) stays its own line. A card's ΔGMV ÷ cost is `card_return`, never "ROI". |
| **Tax** | Juli doesn't calculate withheld VAT or PIT. Don't add tax settings or "trước thuế" labels. |
| **PiShip** (Phí dịch vụ PiShip) | a per-order seller fee line on the Shopee settlement, stored as `order_settlements.fee_piship`. The amount is learned per shop (flat per order since its effective date). Shopee's own definition is unconfirmed. |

## Order statuses (owner 2026-11-18, D2; Shopee and TikTok the same)
| Term | Means | Not |
|---|---|---|
| **returned** | the goods are back with the seller and the buyer is refunded. Revenue 0, no goods cost; the cost is the refund cost below plus the packaging. Not counted in đơn / GMV / AOV. | an open refund |
| **refunded_accepted** | a refund GRANTED and the goods are COMING BACK (a return in progress) (owner #319, 05/12; before: "the refund window is still open"). Revenue 0, cost = the refund cost below. Not counted in đơn / GMV / AOV (owner 2026-11-18). | a refund without a return ("Hoàn tiền ngay"); a finished return |
| **refunded_not_received** | the return parcel is on its way back to the seller. Revenue 0, cost = the refund cost below. Not counted in đơn / GMV / AOV (owner 2026-11-18). | goods already back (that is `returned`) |
| **Refund cost** (owner 2026-11-18) | for `refunded_accepted`, `refunded_not_received` and `returned`: what the settlement deducted from the seller, max(0, −payout) of the order's settlement row, counted as soon as a settlement row exists whatever the status says; no settlement row = no cost yet. Revenue 0. | the sum of the fee / shipping / return-shipping columns (the payout already nets them; summing double counts) |
| **Canonical order tables** | `order_lines`, `order_settlements`, `affiliate_lines`, `stock_history` and the `*_metrics_daily` tables (migration 134, T5): one table per fact for every platform; `day` is the GMT+7 day of the order | Shopee-only tables (`shopee_*` names stay as views for one release) |
| **Source precedence** (owner 2026-11-18) | API > Connector > file. On `order_lines`, `affiliate_lines` and `order_settlements`: a post of the same or a higher rank replaces with its non-null values (a NULL never clears a stored value); a lower-ranked post (a file under the Connector) only fills columns that are NULL in the stored row, and the row's source / rank / version / payload stay with the higher writer (each fill is counted in one `ingest_gap_fill` log line). An order no higher source wrote comes from the file in full (history backfill). | a file overwriting what the Connector read |
| **cancelled** (đơn hủy) | an order cancelled after payment (Shopee returns page, tab Đơn Hủy, `entity_type` 1). Registry `cancelled_gmv` / `cancelled_orders`: ONE formula: Shopee's own day totals (shop_overview `extra.cancelled_sales` / `cancelled_orders`). No total = unknown (a dash); order lines are never a fallback, because a cancelled line can sit outside Shopee's total (05/12). Not a sale. | a refund status |
| **paid-then-cancelled** | an order that was paid, then cancelled. It counts in shop GMV / đơn (and AOV) on its PLACED day (GMT+7), both platforms (D489, D490); it leaves delivered revenue, product rows and the stored line figures. Shopee: only an order Shopee confirmed (shipping_confirm_time set) counts on its placed day; one cancelled before confirmation is never a sale (owner 2026-12-21, Q206). | cancelled before payment |
| **cancelled before payment** | an order cancelled while `paid_at` is empty. Never a sale: in no GMV / đơn on any day, both platforms. | paid-then-cancelled |
| **cancelled line vs cancelled order** (owner 2026-12-21, Q199) | a Shopee order line has no cancellation of its own: every line takes its order's status (cancelled order = all its lines cancelled). Returns and refunds stay per line (`returned_qty`, the returns list). | a line cancelled while the rest of its order is kept |
| **in_transit** (đơn đang giao) | confirmed, handed to the carrier, not delivered. Counted in đơn and GMV, no fee, no profit until delivered. Registry `in_transit_gmv` / `in_transit_orders`. "Đã giao cho ĐVVC" (handed to the carrier) and "Chờ thanh toán" map here. An unmapped status text is NOT in_transit: it is **unknown** (stored NULL, counted in đơn and GMV, shown "-"). | delivered; a refund |
| **Delivered revenue** (Doanh thu đơn thành công) | registry `delivered_revenue` = GMV − cancelled − in_transit − refund (the delivered orders' share of the shop GMV). Unknown-status GMV (`unknown_status_gmv`) is subtracted too (owner 2026-12-06). A dash when `refund_gmv` is unknown. | the order-line GMV |
| **refund_gmv / refund_orders** | Shopee's returned day totals (`extra.returned_sales` / `returned_orders`). A dash (never 0) until they or a refund-status line exist. | the settlement refund cost |
| **payout** (Thực nhận từ Shopee) | registry `payout`: what Shopee transferred for the orders that have an income row. | revenue |
| **Day totals** | the per-day figures Seller Centre states for the whole shop (shop_overview rows; the extra keys `cancelled_sales`, `cancelled_orders`, `returned_sales`, `returned_orders` sit in the row's JSONB `extra`, not in columns). | order-line sums |
| **entity_type** (returns list, read from the page 04/12) | 1 = cancellation after payment, 2 = buyer-initiated return / refund request (has `return_id`), 3 / 4 = failed-delivery return (4 seen once). `return_id` alone never means a return. | a Shopee-documented enum |
| **Returns list → status** (`order_returns`, owner #319 05/12; key = entity_type + `request_solution_text` + `header.status_text_key` suffix; counts are the 700 rows of the 05/12 capture) | entity 1 + "Hoàn tiền ngay" + request_refunded (612) → `cancelled`; entity 3 + validation ("Chờ bạn xác nhận hàng trả về", 19) → `refunded_not_received`; entity 2 + "Trả hàng & Hoàn tiền" + request_refunded + return_info (20) → by `return_info.logistics_status`: goods arrived → `returned`, goods still coming → `refunded_accepted`, any other or unseen value → `unresolved` (values not yet recorded); entity 2 + request_cancelled (6 + 2) or dispute_rejected (1) → `keeps_own` (no refund, the order keeps its own status); everything else → `unresolved`: a refund WITHOUT a return (entity 2 "Hoàn tiền ngay" + request_refunded, 13), entity 3 request_period_ended (18) and request_refunded (8), entity 4 request_approved (1), anything unseen. `keeps_own` / `unresolved` are only counted (by combination, in the `order_returns_applied` log line); no migration, no new status, the line is not moved. A status only moves up (refunded_accepted → refunded_not_received → returned); cancelled and returned are final. The list is read by date range (`create_time_range`, epoch seconds, the orders' window). | |

## Flow and surfaces
| Term | Means |
|---|---|
| **Tổng quan → Phân tích → Quyết định (Đề xuất · Thực hiện · Đo lường) → Tối ưu** | the seller's path. **Tối ưu** is a row of actions on measured cards, not a tab. |
| **Tự tạo phương án** | the 4-step builder: Sản phẩm → Chiến lược → Phương án → So sánh & lưu. It has no "Ẩn / đưa lại listing" and no "Listing combo mới". |
| **Kế hoạch** | the plan: totals of the accepted cards over their date ranges, with goal progress |
| **Juli Connector** | the Chrome extension that reads Seller Centre pages and fills forms. The seller confirms; it syncs status back. |
| **Sample shop** | the ISV reviewer's mock shop. It copies the real app; sample-only code exists only for safety. |
| **Sandbox shop** | the TikTok-side shop of the reviewer (test) account (shops kind `sandbox`, reviewer pin "Shop sandbox TikTok · ghi thật"). Safe to read and write. Not the sample shop. The post-deploy live check and screen walk include it (owner 2026-12-10). |
| **Reader block** | a Connector page that could not be read on a run; shown on Thực hiện with its section and reason (`reader_blocks`). It clears as soon as that page's data arrives again. |
| **Shopee tạm chặn** (`traffic_check`) | Shopee sent a Connector tab to its traffic-check page (`shopee.vn/verify/traffic…`). Connector 0.3.28 stops every read, fill and read-back for 6 h (nothing lifts it early) and Thực hiện shows "Shopee tạm chặn — Juli dừng đến HH:mm". Cause seen 19/11: untrusted clicks by the fill; since 0.3.28 the Connector never clicks on Shopee (guided fill). |
| **password_recheck** | Shopee's "vui lòng nhập mật khẩu Shopee của bạn" dialog on Phân tích bán hàng (/datacenter). The owner confirms it once; the Connector never types it. Not a logout (that is `login`). |
| **Re-read (`reread`)** | the Connector reading again, the same day, the pages a block stopped, right after the block clears. |
| **Real client shop** | production data. Read-only for agents, and never written without the owner. |

## Juli tab (analytics agent, batch-1120)
| Term | Means |
|---|---|
| **Juli tab** | `/juli`, 4th on the rail on both platforms: the seller asks about the shop's numbers (or taps one of 5 templates) and gets a data answer, an explanation, or a draft card. Shown only when `JULI_AGENT_ENABLED` allows the shop. |
| **Chain** | a fixed metric-decomposition drill run by code (orders, CTR, CTOR, GMV, profit + margin, ads, cost_change): formula → scope (source, product) → time (start day), with a bottom-up fallback. The LLM never chooses steps or numbers. |
| **Stop reason** | why a chain ended: explained, within_noise, unexplained, data_stale, data_missing, unsupported, needs_choice, data_answer. It decides whether a card may be drafted. |
| **within_noise** | decided at the bottom of the chain: the explained share is under 70 % and the change sits inside the shop's usual range (or the headline change is under 3 %, the only early stop). Shown as "Không phát hiện gì bất thường". |
| **Draft card** | a card the agent proposes with values from the recommendation engine; it becomes a real card only when the seller taps "Gửi vào Đề xuất" (Tự tạo path, origin `agent`). |
| **Jev** | TypeSafe System One: picks routes, products and cards from option lists the backend builds; reads English JSON only. |

## Who changed the data?
Before saying "Juli changed X", check the actor or source field of the row (Connector, file import, Seller Centre, the owner). Don't assume.

## Shopee fees, cards and origins (batch-1123-a, owner 2026-11-23)
| Term | Means |
|---|---|
| **Phí dịch vụ** | the Shopee fee of a shop enrolled in Voucher / Freeship Xtra: about 5,5 % of the order value after discounts, beside the 3.000đ phí hạ tầng per order. Its rate is learned per shop from the income file (never hard-coded); orders without an income row use it in the fee formula. |
| **Voucher / Freeship Xtra** | the Shopee programme a shop joins to get Xtra vouchers and free-shipping; the fee for it is the phí dịch vụ above. |
| **Shop voucher vs product voucher** (owner 2026-12-21, Q199) | Shopee's **Mã giảm giá của Shop**: a **shop voucher** applies to the whole shop; a **product voucher** applies to selected products only (voucher list `item_scope` shop / items). Both are the shop's own vouchers. |
| **Bundle-deal line** (Shopee "Mua N & giảm x%"; owner Q183, 2026-12-21) | On a bundle-deal line `deal_price` is per unit and already net of the bundle; `bundle_discount` is the bundle's whole discount on the order, information only, never subtracted again. The list price is unknown on such a line (the Connector posts the deal as `original_price`) and the backend never derives one. The order's **shop voucher** is separate and reaches the line through `shop_voucher_share` (order_income split, before and after settlement). |
| **Seller-funded vs Shopee-funded** (owner 2026-12-21, Q199) | **seller-funded**: the seller bears the discount, so it lowers the payout (settlement `seller_voucher_borne`, line `shop_voucher_share`); **Shopee-funded**: Shopee bears it (`platform_voucher_share`), not a seller cost. |
| **Smart voucher** (Voucher Thông Minh của Dịch Vụ Hiển Thị; owner 2026-12-21, Q197) | the DVHT automatic voucher, a **platform-supported voucher**: in the voucher performance list as `creator_type` 2 + `voucher_type` 13, stored per day as `voucher_daily` segment `voucher_dvht`. It is **neither ads spend nor a Discount cost**: the registry keeps it out of every cost; it is kept and shown as its own amount only. |
| **Marketing Centre** (Kênh Marketing; owner 2026-12-21, Q199) | the Seller Centre section for Vouchers, Combos, Flash Sale and DVHT (Dịch vụ hiển thị) pages (`/portal/marketing/...`). |
| **Phí DVHT Nạp Tiền Tự Động** | the income-file column "(từ doanh thu đơn hàng)": ads top-up Shopee takes from order revenue (renamed "Phí dịch vụ hiển thị NTTD"). It is ads spend paid from order revenue, never a platform fee; counted once. |
| **Kế hoạch nháp** | the shop's draft plan: cards accepted but not yet executed or sent to the team; their numbers add up there before the plan is confirmed. |
| **Card origin** | where a card was created: **Tự tạo** = made by hand in the builder; **engine** = the backend rules; **agent** = Juli chat (draft sent with "Gửi vào Đề xuất"); **import** = an outside-Juli file. |
| **Duplicate card** | a card with the same kind, same target (item / variation / campaign key), same changed field and same target value as one that is open (Đề xuất, Kế hoạch, Thực hiện). It is refused with a Vietnamese reason naming the existing card's code; a finished card or one in Đo lường does not block. |
| **Shopee card names** | owner-approved Shopee names on every Juli screen (decision #3): **Mã Giảm Giá** (voucher; "· đơn tối thiểu" / "· không đơn tối thiểu"), **Combo Khuyến Mãi**, **Mua Kèm Deal Sốc** / **Mua Để Nhận Quà** (Deal Sốc types), **Chương Trình Của Shop**, **Flash Sale Của Shop** (a price change alone is **Giá**), **Phân loại hàng**, **Tên sản phẩm**, **Ảnh bìa**, **Mô tả sản phẩm**, **Dịch vụ hiển thị**. Import kinds: "Dịch vụ hiển thị · Mục tiêu ROAS", "Dịch vụ hiển thị · Xoá sản phẩm khỏi chiến dịch", "Tiếp thị liên kết · Hoa hồng", "Tiếp thị liên kết · Chiến dịch mục tiêu". Stored keys do not change. **Mục tiêu ROAS** = the campaign ROAS target setting (Seller Centre wording; not "ROAS mục tiêu"). **Ngân sách hàng ngày** = the daily ad budget (Seller Centre wording; not "Ngân sách mỗi ngày"). |

## Juli Chat terms (batch-1123-a, owner 2026-11-23)
| Term | Means |
|---|---|
| **ROAS hoà vốn** | registry `roas_break_even`: GMV ÷ what an order keeps after giá vốn, fees and vouchers, before ads. The ROAS at which profit after ads is 0. |
| **Đóng góp trước quảng cáo** (`contribution_before_ads`) | registry value: what the orders keep after giá vốn, fees and Ưu đãi (a cost), before ads. Read at shop, product and campaign level from the shared profit service (decisions #36/#37). |
| **Số liệu đến hết dd/mm** | the newest complete day the answer's numbers include (`clip_to_freshness`). Every Chat summary names it with the window. Not the Connector's "Đang đọc đến" status on Cài đặt. (decisions #36/#37) |
| **Ngày sale** | a double day (1.1 … 12.12), the 15th and the 25th (Shopee). Since R1 one reader, `facts/calendar.py`: a `sale_calendar` row first, the base rule for a year with no row (D470, D487). Marked in comparisons; a sale week is never the baseline. Not `flow_glm.calendar_row` (GLM regressors) nor the KPI contract exclusions: different questions (D484 Q2). |
| **Sale calendar kinds** (`sale_calendar.kind`, D487 Q-C) | **mega** = the monthly double day (1.1 … 12.12); **mid-month** = the 15th ("Giữa tháng siêu ưu đãi"; TikTok 13-15); **payday** = the 25th ("Sale lương về"; TikTok 24-25); **tet** = a Tết campaign (a row only, no base rule); **other** = any other platform campaign the owner adds as a row. A span (start_day < end_day) counts every day in it; `peak_day` is informational. Not a shop's own campaign. |
| **Giá vốn** | the cost of goods, VAT-inclusive, per unit / item. Missing giá vốn means profit is not trusted. |
| **Giá vốn thật (real cost)** | a rule the seller entered (`sku_cost` scope `item:variation`, or `product_cost`) that the order line actually matched. Flag `cogs_source` / `cogs_is_real`, set per line (SKU), never per shop. | the 1/3 fallback |
| **ASSUMED** | a line with no matching cost rule: its giá vốn is the 1/3 fallback (`COGS_FALLBACK_SHARE` x list price), source `SRC_ASSUMED`, caption "giá vốn giả định (1/3 giá)". Per line, never per shop. A `sku:` placeholder item (`sku:unmapped`) never matches a rule. | a real cost that happens to equal 1/3 |
| **Unit cost (giá vốn một đơn vị)** | the cost of ONE unit, as the seller enters it and as the engine `_unit_cost` resolves it (`sku_cost[item:variation]` > `sku_cost[seller SKU]` > `product_cost[item]`), before the pack factor. | the cost of a whole pack |
| **Pack factor (hệ số gói)** | how many units one sold line contains: rule `pack_count`, else the name regex (`combo`, `set N`), else 1; a BOM (`pack_components`) overrides. Line cost = unit cost x pack factor. | a quantity ordered |
| **Variation (phân loại)** | the `item:variation` level under a product (Shopee model). A `product_cost` covers every variation of its product; a `sku_cost` on `item:variation` covers one. An order line with an empty `variation_id` uses the product-level cost, or the variation rule only when the catalogue lists exactly ONE variation for the item and it has a rule; otherwise it stays ASSUMED. | the product (item) itself |
| **Tuần** / **tuần trước** / **tuần này** | a week is Mon–Sun. "Tuần trước" = the last complete Mon–Sun. "Tuần này" = Monday to the newest complete day, against the same days last week. |
| **7 ngày qua** | the last 7 complete days. |
| **Đề xuất card** | a card in the seller's Đề xuất tab. Chat points to an existing one (flagging duplicates) or drafts a Draft card; it never sends or executes one. |
| **Ngày chi dưới ngân sách** (tạm, chờ owner) | a day when the shop's ad spend is below its summed daily budget AND it had 0 orders (weekly analysis, Juli Chat). |

## Market category (batch 4 T3, owner 2026-12-04)
| Term | Means |
|---|---|
| **Ngành hàng** | the Shopee category of a listing (owner confirmed 04/12). Not a Juli grouping. |
| **catid** | Shopee's numeric id of a listing's leaf category, stored as a digit string (`category` on market rows). Absent stays absent, never 0. Ids stay internal: no screen prints one (decision #316). |
| **category_path** | the digit-id array of our own product's category, root to leaf (3 ids seen), no names. Our leaf = `category_path[-1]` = the market `category`. |
| **Market row** | a stored Shopee search result. A **listing row** is one card (its own catid, ad cards too). A **keyword row** is the (keyword, sort) group: its category is the most common catid of the non-ad cards, a tie goes to the lowest position, none gives empty. |
| **Ad card** | a sponsored card in Shopee search results (`is_ad`). It keeps its catid on its listing row but casts no vote for the keyword row. Not DVHT. |

## Pipeline states (W49, owner decision 2026-11-30)
| Term | Means |
|---|---|
| **Slice** | one executor track of a batch (`<batch>/<slice>`, e.g. `t1`), with its own worktree, branch and acceptance table |
| **Ready** | a recorded state: `state.py ready` found the gate VALID for the PR's merge commit tree and every acceptance row with evidence. Saying "ready" without that command's `ready:` line is "in progress". |
| **Done** | a recorded state: `state.py done` found the slice ready, its deploy tag recorded as success and the LIVE row filled |

## Missing and unfinished data (batch 4 T5/T8, owner 2026-12-05)
| Term | Means | Not |
|---|---|---|
| **unknown (vs 0)** | a figure no source states. Shown "-" with the coverage % and the unknown-order count, never 0, never a guess. An order with any unknown operand (fee, discount, commission, cost not assumable, status) is dropped whole from every profit numerator and denominator; it stays in GMV and đơn. Ad spend: a day the Connector states 0 is 0; a day with no cost figure is unknown (stored NULL). | a stated 0 |
| **unsettled** | a delivered order whose settlement row has not arrived: fee and profit unknown until it does; in GMV and đơn. | cancelled |
| **known_orders** | orders whose every counted line has all its costs; profit and its coverage ("trên N đơn có chi phí") are on them. `unknown_orders` = the sale orders in the GMV that are not. | all orders |
| **unmapped item** (`sku:unmapped`) | the one item id of a line whose SKU the catalogue does not know; its SKU stays in the sku columns. No category, no learned fee rate, never matches a cost rule; counts in shop totals only. A re-post never overwrites a stored item id with it. | a real product |
| **Placed (đặt)** | the order-placed basis of the Shopee ads report and Connector ad figures. Ad GMV and ROAS are placed. | confirmed |
| **Confirmed (xác nhận)** | the confirmed-order basis used by the shop totals. Never divide a placed figure by a confirmed one; a direct mixed-basis ratio is withheld. | placed |
| **Channel overlap** | `max(0, ads GMV + affiliate GMV − total GMV)`: GMV claimed by both channels. The partition is affiliate-first (owner 2026-12-05): affiliate takes its GMV, ads the rest, organic what remains. Registry `channel_overlap_gmv`. | a negative number |

## Connector drift and freshness (batch 5, owner 2026-12-07)
| Term | Means | Not |
|---|---|---|
| **hard drift** | the Connector finds that a Shopee page answer no longer has the shape it expects (for example a money scale that looks changed, an empty product list with a total above 0, an item with no id). The dataset posts zero rows, is saved as stopped for that Connector version and the backend answers 409 `dataset_in_drift` until a newer version or an `ok` report. | a soft drift |
| **soft drift** | only one part of a Shopee answer has an unknown shape (for example a campaign row with no model id, type, dates or price). The rest of the snapshot posts; only that part's fields are left out. Since 0.3.38 the Connector logs it (dataset and field names only); nothing is sent to the server (a counter is planned, batch 6). | a stopped dataset |
| **freshness alert** | the Ops-only email (one per shop per VN day at most, `alert_shop`) raised when a missing day is about to expire from the read window or a reader has been silent. Task `juli_backend.connector_freshness_alert`. The seller sees no text from it. | a seller notice |
| **beat** | an entry of the Celery beat schedule (`celery_app.py`). The `connector-freshness-alert` beat runs daily at 03:30 UTC (10:30 VN) after the main pass. | a task itself |
| **stated 0** | a day total that carries a figure key with the value 0 (for example cancelled sales "0"). Key present = the day is covered with 0; key absent = no Shopee total that day = not covered, never 0. Live and stored paths use the same rule. | an absent key |
| **partial total** | a window's cancelled or returned figure when only some counted days carry the key: the sum of the days that carry it, with the coverage kept as data (`cancelled_coverage` / `returned_coverage`: days with, days, share). Shown on the cancelled / returned row only; every figure derived from it (delivered revenue, "Doanh thu đơn thành công", refund row, unattributed GMV, in-transit and unknown-status rows) is unknown while coverage is under 100 %. `cancelled_complete` is true only at exactly 100 %. No UI caption (D345, D350). | a full total |
| **coverage** (day totals) | days with the key / counted days, where a counted day is a day with a Shopee total row. | a data-freshness % |
| **version gate** (freshness) | a shop whose Connector is below 0.3.38, or of unknown version, is judged on the 30-day windows only (`read_days.wants_v2`); 0.3.38 and newer are also judged on the 60-day band. | a feature flag |

| **closed-day re-read** (A4) | a day's Seller Centre shop totals (`shop_overview`) and ads campaign rows (`ads_campaign_daily`) count as read only when captured at least 24 h after the day closed (GMT+7). An earlier capture stays a hole and is re-read once; a re-read with the same body still records the later read. | the 48 h primary rule |
| **standby handoff** (D401) | an install with Seller Centre open and a fresher heartbeat takes the main-reader role after 3 h of primary silence; 48 h stays as the fallback for installs without Seller Centre. | a manual role switch |

## Card lifecycle (batch 9, owner D375 / D387 / D404 / D413)
| Term | Means | Not |
|---|---|---|
| **write method** | how a card's change reaches the platform, one per kind (`kinds.write_method`): `connector_native`, `connector_non_native` (Shopee, Connector fill or the same Seller Centre page by hand) or `api` (TikTok, a backend job at the start time, VN). | the card kind |
| **native schedule** | the kind's Seller Centre creation form takes a future start, so Shopee itself holds the change until then (D413 capture 2026-12-10: product discount, combo, add-on, gift, flash sale, the three vouchers, new ads campaign, affiliate target campaign and invite). Such a card's fill job is served any time before the start, and the job's start/end are set from the card's planned start/end when it is served. | a Juli reminder; a non-native kind (held until its planned start, VN day) |
| **quá hạn** | the card's period ended without execution (D375). History is kept, the product queue is freed, and the seller edits the dates or options to re-plan it; nothing is auto-cancelled and no reminder is sent. | đã đóng; failed (API retry outcome) |
| **không kết luận** | a card still unconfirmed 7 days after its window would have ended closes with this outcome (D387). | a negative result |
| **product hold** | a card locking its product against other cards. Removed (D404): no card state locks a product; the duplicate-card rule and one product = one ads campaign still apply. | the duplicate-card rule |

## Data layers (owner D436, 2026-12-14)
| Term | Means | Not |
|---|---|---|
| **raw / bronze** | data exactly as it arrives: Connector, platform APIs, file imports, Demo user entries. Every write lands here first. | cleaned or aggregated data |
| **silver** | cleaned, typed per-shop per-day rows, not aggregated. | a dashboard total |
| **gold** | precomputed per-tab tables read by key lookup, rebuilt automatically by triggered jobs after a write. | a table a seller edits |
| **main tabs** | Tổng quan, Phân tích, Quyết định (Đề xuất, Thực hiện, Đo lường), Tối ưu (hand-off), Dữ liệu shop, Juli chat; Shopee and TikTok are the two platforms. | |
| **SKU-day** | one row per shop, SKU (variation) and day: the 21 per-model fields (placed, paid and confirmed sales, units, buyers, add-to-cart) kept from the Data Center product call `models[]`; the R0 silver dataset. | the product-day row (one product, all variations summed) |

## Kernel and facts library (R1, D461 / D469 / D484 Q12, 2026-12-16)
| Term | Means | Not |
|---|---|---|
| **kernel** | `juli_backend/core/`: the small shared base every layer may import: money (`ZERO`, `safe_div`, `rate_div`, coercions), `Window` and the calendar helpers, ops access. It has no business rules about Shopee or TikTok. | the facts library; a service |
| **Window** | the one calendar window (start, end, days, kind) in `core/windows.py`. `services/shopee_analytics/windows.py` re-exports it at the old path. | the stored period rows (`choose_periods`); Chat's calendar presets |
| **facts library** | `juli_backend/facts/` (layer L1, above `core`, `models` and `repositories`, below `services`): the one place that says what an order status means, which day a screen ends on, and who writes the stock history. It imports no service. | a screen's own rule; `services/` |
| **anchor** | the last complete day every Shopee screen's window ends on (`facts/anchor.py`): the last `shop_overview` day, or the last complete `shop_metrics_daily` day when that differs; a shop with neither (a TikTok shop) uses its newest complete layer-4 day. The payload names it. | Chat's calendar anchor (`analytics_agent/windows.anchor_for`); the KPI contract's `default_as_of` |

## TikTok ads (Business API; batch-1211 DESIGN.md §1–3, owner-approved; R0)
| Term | Means | Not |
|---|---|---|
| **Business API** | TikTok API for Business (Marketing API v1.3, host `business-api.tiktok.com/open_api`): TikTok's ads platform API. Its own app (`TIKTOK_BUSINESS_APP_ID`), token, host and rate limit (10 QPS / 600 QPM per app; `/gmv_max/report/get/` 8 QPS). Juli reads it only (R0: no write endpoint). | the Shop Partner API Juli uses for orders, products and fees |
| **advertiser grant** | one TikTok for Business user's advertiser authorization, bound to the Juli shop it was started from: a long-term token with no expiry and no refresh token, covering every ad account (advertiser) that user can reach. Stored encrypted in `tiktok_business_grants` (kind `advertiser`); a newer exchange by the same user replaces it; an "Access token is invalid" answer marks it `needs_reauth` ("Kết nối lại"). | a `tiktok_credentials` row; the account-holder (TikTok profile) token |
| **GMV Max** | TikTok Shop's automatic ads campaign (Product GMV Max, Live GMV Max; `ad_type` `gmv_max_product` / `gmv_max_live`). One exclusive ad account per shop runs it. Its numbers (`cost`, `gross_revenue`, `orders`, `roi`, per day × campaign or × SPU) come only from `/gmv_max/report/get/`, up to 24 h late; `gross_revenue` includes TikTok's platform subsidies. | the general report `/report/integrated/get/` (auction ads only) |

## Shopee API source (G-1218-shopee-api v3, D491 / D523 / D529)
| Term | Means | Not |
|---|---|---|
| **Shopee API source** | data pulled server-side with Juli's Shopee apps (ingest `source="api"`, platform `shopee`). A second source ranked beside the Connector in the same pipeline (D491); the API ranks above the Connector for orders, income, products, promotions, returns, ads and affiliate (D523 Q1, v3 Q1). Traffic, funnel, day totals, search keywords, livestream, video and market search stay Connector-only. | a second pipeline; the Juli Connector |
| **Juli Shopee apps** (`erp` / `ads` / `ams`) | three Open Platform apps of one Juli account, served by one backend service (D529). `erp` (ERP System): shop, products, orders, income, promotions, returns. `ads` (Ads Service): CPC ads and GMV Max. `ams` (Affiliate Marketing Solution): open and targeted affiliate campaigns. Each has its own partner id and key. | three services; three Juli accounts |
| **Shopee connection (grant)** | one shop's authorization of one Juli app, with its own tokens and expiry (7 to 365 days, the seller's choice). A shop has up to three grants; `erp` is required, `ads` and `ams` are optional. **`terms_pending`** (`ams` grant only): the shop's main account has not yet accepted the AMS terms in Seller Centre (Kênh Marketing › Tiếp thị liên kết). The grant stays `active`, affiliate cards route to the Connector and the affiliate pull skips the shop until the seller accepts. | `needs_reauth` or a failed connection; the seller's Shopee login |
| **API writer** | the executor port `shopee_api`, beside `connector_command` (fill jobs) and `tiktok_api`: it writes an approved card through the Shopee API, then reads it back. | the Connector fill, where the seller confirms |
| **Route label** | the text on a card in Đề xuất and Kế hoạch, and on a Chat draft, that says before approval whether Juli writes the card through the API or the Connector fills it for the seller. The route is chosen per card; a shop with no connection keeps the Connector (D523 Q2). | the card kind; the source rank |
| **Payload allowlist** | `services/privacy/payload_allowlist.py`: one entry per endpoint, fails closed on an unknown endpoint. No buyer field (name, username, phone, email, address, note, tracking, buyer message) passes, masked or not. | the Connector's own allowlist |
| **Masked buyer details** | buyer name, phone, email and address as Shopee returns them without the PII declaration. Juli never requests them unmasked (the Go Live PII declaration stays OFF) and drops them. | stored buyer data |

## Market Search (spec G-1217-etl-two-platform v7 §3 and §11.1 ETL-I2; D494, D495, D600)
The first four rows are v7 §3 verbatim (owner 2026-12-17). Shop type, competitor and pin / removal come from the v7 ETL-I2 row with D494 / D495. The two rows marked "(proposed, owner to check)" have no grilled definition yet (D600).

| Term | Means | Not |
|---|---|---|
| **Duplicate product (Market Search)** | the same branded product sold by several shops, namely the brand's own store and its licensed distributors, on Shopee or TikTok. Market Search counts it once, as one product group with several sellers. | |
| **Market Search** | a background job in Juli that reads keywords, categories and prices from ShopeeAnalytics and from competitors. | |
| **Traffic** | Organic / TTLK / Ads. | |
| **Funnel** | Shop tab, Product tab, Live and Video. | |
| **Shop type** | a competitor listing's seller kind: official brand store / Mall, licensed distributor, or other, read from the listing's badges (ETL-I2). Market Search keeps every seller of a product group with its shop type (D495). | |
| **Competitor** | the top N per main keyword and category from Shopee search page 1, read by the Connector in the seller's browser, counted as distinct products (a duplicate product once), plus the seller's pins and minus the seller's removals (ETL-I2, D494, D495). | |
| **Pin / removal** | the seller's own edit of the competitor list: a pin adds a competitor and always stays; a removal takes one out (D494). Set through Ops in W4 as an interim step; seller pins come later (D599). | |
| **Market-tool CSV** (proposed, owner to check) | the CSV the ShopeeAnalytics market tool exports ("Nghiên cứu thị trường" → "Xuất CSV"), the only ShopeeAnalytics tool with an export. The owner exports it in their own browser and uploads it through Ops; it lands raw with its source and collected date, and a blank cell is stored as missing, never 0 (ETL-I1). | the keyword lookups (no export) |
| **Main keyword** (proposed, owner to check) | one of the few keywords that best describe what a seller's products are searched by; the Connector reads Shopee search page 1 for each of them and each main category to find competitors (ETL-I2, D494). | every keyword in a product title |

## Bottleneck engine (G-1217-bottleneck-engine v3 §3, owner 2026-12-17, D496 / D499 / D507)
| Term | Means | Not |
|---|---|---|
| **Engine window** | the current period the bottleneck engine judges: 7, 30 or 90 days, default 7, set per shop in Settings (`engine_window` rule). | the calendar `Window` of `core/windows.py` (start, end, days, kind), which is a date range |
| **Level (engine)** | Shop or Product. Each has funnel metrics (Views = product impressions, CTR, CTOR, AOV) and Cost metrics (Ads, Affiliate, Discount). GMV = Views × CTR × CTOR × AOV. | Live and Video (out for now) |
| **Baseline (engine)** | the same metric over the period before the engine window: 84 days for 7 and 30, 180 days for 90. | a period that includes the window |
| **Floor / ceiling** | floor = baseline − z·σ with z = 1.28; σ = max(the spread of rolling windows, the count noise). Cost metrics have a ceiling (baseline + z·σ). | a fixed threshold |
| **Critical** | a metric below its floor (above its ceiling for cost). | Chat's "critical" read |
| **(a) / (b)** | (a): the biggest drop against the metric's own baseline. (b): the gap to the shop's value, CTR and CTOR only (shop ratio of totals over products with sales). | |
| **Thin product** | a product with too little data; it uses the credibility blend of its own and the shop's value. | |
| **Materiality** | a signal counts only when ΔGMV or Δprofit is at least 1 % of the period's GMV. | |
| **Card key** | shop × level × product (or shop) × metric. | |
| **W / W\* / R** | W: Juli writes it today; W\*: a target write built by an item; R: recommend only. | |
