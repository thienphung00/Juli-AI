# Decisions

From the grilling session of 2026-10-05 (owner + Claude). New decisions get the
next number. Mark owner-unconfirmed ones as PROPOSED.

> Decisions D1–D27 (G1–G4, the defaults taken, and D20–D27, recorded 2026-10-05 to 2026-10-11) are in [`archive/DECISIONS-pre-2026-10-12.md`](archive/DECISIONS-pre-2026-10-12.md), moved verbatim (P53 / D62). They still apply unless amended below. Index (the first line of each):

- **D1** — The fast track is a long-running branch (`fasttrack/optimize-product`) → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D2** — `main` is frozen while the fast track runs. Production deploys from → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D3** — Freeze point: #2079 merged; #2077 parked (cherry-pick if needed); → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D4** — Direct work: no PRDs, issues, slices, Executor/Review artifacts, → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D5** — Target: P(order | product, day) (orders per product per day), ranked → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D6** — On client shop A, the model's score and recommendation are visible before → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D7** — A shop connecting triggers data collection automatically. Every → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D8** — Pre-deploy check (`fasttrack/check.sh`, run by the manual deploy): → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D9** — Poll speed-ups: → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D10** — Two-phase backfill on connect: → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D11** — Scoring runs once when the fast backfill finishes, then once a day → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D12** — Optimize Product pipeline: → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D13** — v1 execution on the real shop: → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D14** — Day 7 is a check-in: clearly worse than expected → recommend a → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D15** — Priority = the largest expected **gross-profit gain** from a → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D16** — Two linked models: → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D17** — Quality bar: on a held-out last 14 days the model must beat the → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D18** — No cost entered → rank by revenue gain. Cards carry a one-field → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D19** — Competitor matching is automatic: FastMoss search (region=VN, l3 → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D20** — Production deploys from the fast track are triggered by pushing a → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D21** — The demo becomes the product (owner, 2026-10-08). demo.app-juli.com is → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D22** — Optimize Product recommends in three tiers; FastMoss is not a → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D23** — UI follows the sales demo video; decisions recorded in → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D24** — Recommendation pipeline for all four streams (owner grill, → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D25** — Internal console ("ops") for the Juli team (owner grill, → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D26** — Cards right after connecting: "quét nhanh" (owner, 2026-10-10). → [archive](archive/DECISIONS-pre-2026-10-12.md)
- **D27** — Juli Ops: speed, confirmations, audit log (owner, 2026-10-11). → [archive](archive/DECISIONS-pre-2026-10-12.md)

## Later decisions

- **D28** — Juli Ops: number reliability, OpenAI limits, shop terms (owner, 2026-10-12).
  Artboards: canvas "Thiết kế UI flow", row "Juli Ops · độ tin cậy số liệu, giới hạn
  OpenAI, thời hạn shop (D28)" — `OpsSimBand`, `OpsOpenAICap` (tab Chi phí),
  `OpsShopTerm` (tab Thời hạn). Main nav: Tổng quan · Mô phỏng · Chi phí · Thời hạn ·
  Nhân viên · Nhật ký.
  1. **Band of the window mean (11A).** A Mô phỏng cell shows "Dao động TB N ngày: ±X %"
     = 1.2816 × stdev(daily values) / √(days present) / mean; the daily p10–p90 band
     ("Mỗi ngày: ±Y %") is shown on hover / click. "Đo được" compares a target to the
     window band, so it shrinks from 7 → 14 → 30 days.
  2. **Low-data cells (3C):** fewer than 30 clicks (CTR) or 30 orders (CTOR, AOV) in the
     window → the value stays but is grey with a "*" mark, a dashed cell, a grey "~"
     trend chip and "ít dữ liệu · N đơn"; a target on it reads "Ít dữ liệu".
  3. **System OpenAI limit (5A), tab Chi phí:** monthly system cap (default $50,
     Admin-editable with a confirm dialog). ≥ 80 %: banner on every Ops page + one email to
     Admins per month. ≥ 100 %: no new OpenAI calls for any shop (drafting, content
     analysis, agent runs); cards are still emitted; the seller sees "Juli tạm dừng soạn
     nội dung mới". Each shop's own cap (default $5) is editable per row ("· riêng").
  4. **Shop terms (6A), tab Thời hạn:** manual extension by package only — 30 or 365
     days — recorded as a *subscription period* (shop, plan, starts_on, ends_on, source
     `contract` | `payment`, reference = contract no. / payment id, unique per source,
     actor). A still-active shop's new period starts at its current end; an expired one
     starts today. Expiry = latest `ends_on`. States: còn hạn; sắp hết (≤ 14 days);
     ân hạn 7 days after expiry (Juli runs, seller sees an amber reminder to contact
     lienhe@app-juli.com); then **chỉ xem** (no new cards, no runs or drafting; data sync
     continues so the shop resumes at once). Admins see days left and may extend without
     limit. A shop with no period yet is "Chưa đặt thời hạn" and is NOT restricted.
  5. **Payment-ready:** the future payment system calls the same grant function with
     `source=payment` and its transaction id (idempotent on the reference); Ops needs no
     change.

- **D29** — How Juli diagnoses and sets KPIs for volatile metrics (owner, 2026-10-12).
  Context: Client shop A's Thẻ sản phẩm moves ±26 % impressions and ±66 % CTOR per day, so a
  7–14-day gap against the shop median is mostly noise; the ranker ignored volatility.
  1. **Adaptive window (16.1A):** per product, the shortest of 14 → 30 → 60 days with
     ≥ 30 clicks (CTR) / ≥ 30 orders (CTOR, AOV); otherwise "ít dữ liệu", no diagnosis.
  2. **A problem starts at GMV (16.2):** a product is a candidate only when its GMV fell
     by more than its own volatility band versus its stable level; then GMV is split into
     Hiển thị × CTR × CTOR × AOV to find the metric that caused it. The same band is the
     basis of the KPI.
  3. **Reference (16.3A):** the higher of the shop median, the product's own earlier stable
     level, and a category benchmark when available.
  4. **Several levers, one metric (16.4A):** one card chain per (product, lever), but a
     product has ONE target metric at a time; several levers may run together only within
     that metric (e.g. CTR: Ảnh bìa A + Tiêu đề T), never CTR and CTOR at once, so results
     stay attributable.
  5. **Stable first (16.5A):** ranking prefers products with stable traffic (low CV); their
     KPIs are more precise.
  6. **Confidence on the card (16.6A):** "Độ tin cậy: Cao / Vừa / Thấp" from data volume and
     volatility.
  7. **KPI target (17.1A):** = the 16.3 reference, clamped to [current + 1 × window-mean
     band, current + 3 × band] (below 1 band it cannot be measured; above 3 it over-promises).
  8. **Success (17.2A):** the target metric's window mean moves by more than 1 band in the
     right direction AND the product's GMV does not fall by more than its band. Day 7:
     "Đang lên" / "Chưa rõ"; day 14: "Đạt" / "Một phần" / "Không đạt".
  9. **Guard metrics (17.3A):** the hold threshold of every non-target metric = its own
     window-mean band (replaces the fixed ±3 %); editable.
  10. **Volatile products (17.4A, CV > 30 %):** cards still allowed, KPI shown as a range
      (e.g. "CTR 3,2 % → 3,8–4,4 %"), confidence "Thấp", judged at day 14 only.
  11. **Who sets it (17.5A):** Juli proposes; the seller may edit within [min, max] when
      approving; **Juli Ops Admins may change every level per shop** (bands, KPI range
      multipliers, guard thresholds, data minimums) — Ops is where each shop is tuned
      before the seller uses demo.app-juli.com.

- **D30** — Baselines, external changes, Quality Score and Performance Prediction
  (owner, 2026-10-12). What Juli has today: daily per-product performance since
  2026-03-16 (reconstructable); price / title / description / images / promotions are
  current-state only (no history) except Juli's own writes (`run_write_values`).
  1. **Record history from now (18.1A):** (a) a daily product content + SKU price snapshot
     (only products whose TikTok `update_time` moved are re-read), with a content hash;
     (b) promotions persisted in tables (activities incl. expired/deactivated, with dates
     and per-SKU activity price), backfilled once from the Promotion API; (c) a full
     baseline frozen at approval and again at execution: 14-day metric pre-series, price,
     active promotions, Quality Score, TikTok listing codes, content hash.
  2. **Quality Score, layer 1 (18.2A):** 0–100 per product, rule-based, daily, no OpenAI:
     completeness (title length, description ≥ 200 chars with sections/images, ≥ 3
     sub-images, video, attributes), search fit (SEO words / Opportunities keywords in the
     title, category vs Recommend Category), TikTok listing diagnosis codes, and a rule
     list of risky claims. An OpenAI truthfulness check runs only when the seller approves
     a content card (D24 unchanged).
  3. **Performance Prediction, layer 2 (18.3A):** per (lever, Quality-Score gap) a prior
     lift from TikTok Academy guidance, calibrated by measured day-14 results — shop-level
     when the shop has enough results, otherwise fleet-level (shrinkage) — output as a
     range CTR/CTOR → GMV with confidence, feeding the D29 KPI.
  4. **External changes (18.4):** subscribe TikTok webhooks **15 Product information
     change** (`changed_fields`, `update_time`), **63 Activity change** (promotion
     CREATE / UPDATE / DEACTIVATE with the products and SKUs added or removed — richer than
     39 Activity status change, which stays as a fallback), **16 Product creation**
     (baseline from day one, new-product rules), plus 18 / 5 / 37 / 27 / 68 already
     available; 25 Opportunity matching waits for the Opportunities/keywords work; on an event Juli re-reads the product, diffs
     it against the snapshot and records an "external change". A daily `update_time`
     reconciliation catches missed webhooks and price changes (no price webhook). External
     changes appear on the product timeline; a measured card overlapping one reads "bị ảnh
     hưởng bởi thay đổi khác" instead of crediting Juli. Unknown webhook types are already
     acknowledged (200) and stored raw, so events from today can be replayed.
  5. **Internal only (18.5B, amended by owner 19):** Quality Score and Performance
     Prediction are internal algorithms that pick, rank and size cards (D29 KPI range and
     confidence); no Ops tab or monitoring screen. What surfaces is only their effect on
     the cards (ranking, "Độ tin cậy", KPI range) and, on a measured card, "bị ảnh hưởng
     bởi thay đổi khác" when an external change overlaps. Scores stay queryable in the
     database / logs for debugging.

- **D31** — Shopee data, the Juli Connector extension, and change strength
  (owner, 2026-10-12). Research: Open Platform corpus (455 APIs, push codes) in
  `~/shopee-corpus/open-platform/`, Seller Centre internal data calls in
  `~/shopee-corpus/seller-centre-internal/`, Shopee Uni VN (1,387 docs, SQLite FTS,
  `query.py`) in `~/shopee-corpus/edu/`. Boards: "Shopee · 4 luồng × chỉ số",
  "Shopee · hành động theo chỉ số", "Shopee · nguồn dữ liệu".
  1. **Scope (S1A, S4A, S5A, S8A, S9A, S11A, S12B):** Shopee VN only; the same frame as
     TikTok: 4 streams Thẻ sản phẩm / Video / Live / Tiếp thị liên kết, Dịch vụ Hiển thị
     (ads, lever Q) as an overlay row; the same 4 KPIs (Hiển thị, CTR, Tỉ lệ chuyển đổi,
     AOV → GMV), funnel steps only for diagnosis; a separate "Sức khoẻ shop" band (V, U);
     the same lever letters A–U.
  2. **Official API (S2, S6B, S7B):** the owner registers an Open Platform partner account
     and applies for all five app types now (ERP, Ads Service, AMS, Video Management,
     Livestream Management); Juli writes its own thin Python client (HMAC signing, 4 h /
     30 d token rotation, the shared per-shop rate limiter).
  3. **One ingest gateway (S13 → given):** every source (official API, the extension, a
     file upload fallback, data vendors) lands through one normalized ingest contract,
     tagged with its source and confidence; diagnosis and cards read only the normalized
     form.
  4. **Juli Connector, a Chrome extension (S14 → main source, S17B, S18A):** the primary
     source for what the API lacks (per-source and per-product × source traffic,
     funnel). It runs in the seller's own logged-in Seller Centre session with the
     seller's consent, never stores a password, and syncs on its own once a day while the
     browser is open, at a human-like low rate. Released Unlisted on the Chrome Web Store
     to pilot shops first, Public later. File upload stays only as a fallback.
  5. **Later / never (S15A, S16A):** a Juli MCP server comes after cards and measurement
     are stable (read-only first); a server-side bot logging in as the seller is never
     built.
  6. **Recon (S20):** the gateway and the extension skeleton start now; a second Seller
     Centre pass on a shop with orders (item rows, level-2 sources, Ads / Live / Video /
     AMS / shop-health / finance pages) is pending and gates the per-item readers.
  7. **Change strength (owner, after the volatility explainer):** a change is compared
     with the COMBINED band of both windows, √(a² + b²); because daily values are not
     independent (weekday effect, runs), the band is optimistic, so one shared rule grades
     every comparison: |change| ≥ 2 × band → "Thay đổi rõ"; 1–2 × band → "Có thể thay
     đổi"; below → "Trong dao động". "Not random" is not "caused by Juli": a day-14 result
     still needs no overlapping external change and holding guard metrics (D29/D30).
     A met day-14 target whose strength is "likely" or "noise" reads "Đạt · chưa chắc
     chắn" (S22A: a weaker result never gets a stronger label). Card candidates keep the
     1 × combined band (catch "likely" falls); certainty shows through "Độ tin cậy".
  8. **Copy (owner):** one vocabulary across the system, the Ops guide and the seller
     guide: the seller guide uses the on-screen labels only, never backend, endpoint or
     team terms.
  9. **TikTok and the connector (S21A):** the ingest gateway serves TikTok now (e.g.
     a seller-entered ad spend lands as source `manual`); TikTok ad spend moves to the
     TikTok API for Business once that app is approved; a Juli Connector reader for TikTok
     Seller Center is built only after the TikTok Shop partner terms are reviewed, and
     only for data with no official route (Juli's partner API access is not risked).
  10. **Watching platform changes (owner):** TikTok Shop and Shopee change their APIs and
      docs often. A scheduled watcher snapshots both platforms' API docs (endpoint list,
      request/response fields, push/webhook catalog, changelogs, SDK releases), diffs
      against the stored snapshot and opens one GitHub issue per change set, flagging
      endpoints Juli calls. At runtime every client (TikTok, Shopee, the connector)
      reports schema drift (missing or unexpected fields) instead of failing silently;
      Shopee push 5 `shopee_updates` is logged as a platform notice.

- **D32** — A card's KPI is set and measured on the channel its lever acts on (decision S24C,
  fast track P27, 2026-10-12). Context: D29 read the target metric over ALL channels, so a cover
  image change (seen only on the product card) was measured against CTR diluted by Video / LIVE
  traffic it cannot move, and the band of that mixture was wide (a real card showed "▲ 12–39 %").
  1. **Lever → channel:** Ảnh bìa, Tiêu đề, Mô tả → Thẻ sản phẩm (A-33 `PRODUCT_CARD`: search,
     recommendation, shop page, Shop Tab); Giảm giá, Flash sale, Giảm phí vận chuyển, Mua nhiều
     giảm nhiều → all channels (a price shows everywhere). Video / LIVE stay the content cards'
     (P14-E, already read on their own stream). Map: `optimize_product/kpi_channel.LEVER_CHANNEL`.
  2. **What is per channel:** the stored A-33 breakdown (`traffic_breakdown` impressions + CTR →
     clicks, `sales_breakdown` GMV) per product-day — so Lượt hiển thị and CTR. No per-channel SKU
     orders are stored, so CTOR and AOV stay all-channel (ADR-106 Amendment 2).
  3. **On the channel:** the adaptive window (D29.1), the window-mean band (1.2816 × stdev / √n /
     mean), the KPI clamp (kpi_min..kpi_max × band), the reference (the channel's shop median and
     the product's earlier level on it; the all-channel category benchmark is not used), "Độ tin
     cậy" (the channel's clicks and impressions CV), the GMV estimate (the channel's GMV/day), the
     "already at target" withdrawal, the pre-D29 re-score, and the day-7 / day-14 verdicts,
     strength and "target reached". The GMV-first trigger and the decomposition (D29.2) and the
     guard bands + GMV hold (D29.8/9) stay product-wide.
  4. **Fallback:** when the channel window is "ít dữ liệu" (< Dữ liệu tối thiểu clicks on the
     longest window) or the product has no breakdown rows, the KPI uses all channels and
     `kpi.channel = "total"`; otherwise `kpi.channel = "product_card"`. A card from before D32
     has no `kpi.channel` and is measured on all channels as before.
  5. **Copy:** the card's window note reads "· 30 ngày · đo trên kênh Thẻ sản phẩm" or "· 30 ngày ·
     đo trên tất cả kênh"; the Đo lường target reads "CTR · đo trên kênh Thẻ sản phẩm"; an
     all-channel card's KPI label is the metric alone ("CTOR"), no longer "CTOR - Thẻ sản phẩm".

- **D33** — Many cards per shop: an opt-in quota per cell (product owner, fast track P28,
  2026-10-12). Context: each card targets +5–10 % on one metric, so a seller should see several
  at once — up to 5 open cards per (metric × traffic stream), e.g. 5 for CTR and 5 for CTOR on
  Thẻ sản phẩm. Trial on one shop first; every other shop unchanged.
  1. **Switch:** three team tunables in the existing `shop_rules.diag_tunables` row (no
     migration, no env): `card_quota_mode` (default off), `card_quota_per_cell` (5, 1–20),
     `card_quota_max_open` (40, 5–100). Juli Ops → Cài đặt shop → "Nhiều thẻ mỗi ô (thử
     nghiệm)", Admin only, audited like the D29.11 tunables.
  2. **Cells:** a card's cell is `<target metric>@<kpi.channel>` (D32: `ctr@product_card`,
     `ctor@total` …); `content_video` / `content_live` are their own cells; a pre-D32 card is
     `@total`, a pre-D29 card takes its stage's metric, anything else is `other`.
  3. **Mode on (emission budget):** the D24.21 daily slots (3 Juli / 1 Seller Center /
     1 content) and the default daily / weekly limits are replaced by ≤ `card_quota_per_cell`
     OPEN cards per cell under an overall open cap of `card_quota_max_open`; a draft whose cell
     is full is suppressed `cell_cap`. Kept: validity / expiry, the 7-day cooldowns, D29.4 (one
     target metric per product, enforced at emission), `ops_disabled`, the gift exclusion, a
     daily / weekly / open limit Ops set explicitly, and the seller's "Số thẻ mở cùng lúc"
     (still only lowers the cap, so it wins). The planner keeps 3 × N candidates per cell
     instead of 30 per executor type.
  4. **Mode on (planner):** (a) price levers read stored facts: the discount cap is "set" when
     the shop has `default_max_discount_pct` or any SKU `max_discount_pct` rule; a running
     product discount / flash sale (`promotion_activities`, not ended, product not removed)
     blocks Juli's product discount on that product; a running Mua nhiều giảm nhiều blocks
     BMSM. Flash sale and shipping discount still need gates no stored data gives (they stay
     off). (b) **S28B "below shop level"**: a product whose GMV did NOT fall (D29 `no_gmv_drop`)
     but whose CTR / CTOR / AOV sits below the shop median by more than one band of its own
     window (enough data: not "ít dữ liệu", median with enough peers), and also below the
     channel's median on the lever's channel, gets a card: the metric furthest below; KPI =
     the minimum clamp alone (current + KPI tối thiểu × band, a point); "Độ tin cậy" Thấp;
     ranked after every GMV-drop card; payload `reason_code = "below_shop_level"`; seller copy
     "CTR của sản phẩm trên kênh Thẻ sản phẩm thấp hơn mức chung của shop (x so với y); doanh
     thu không giảm, đây là cơ hội tăng thêm". (c) The Quality-Score lever weight (D30.2,
     up to 1.5× for listing levers) is neutral, so price levers rank like listing levers.
  5. **Mode off:** byte-identical behaviour (tests compare a shop with no row and one with the
     mode explicitly off; the planner's proposals are equal with the quota inputs passed).
  6. **Reachable cells today** (from what P1 stores): `impressions@product_card` /
     `impressions@total` (title, D29 drop only), `ctr@product_card` / `ctr@total` (cover image,
     title), `ctor@total` (description; product discount when the cap rule exists), `aov@total`
     (BMSM), `content_video`, `content_live`. CTOR and AOV per channel are not reachable (no
     per-channel orders, D32.2).

- **D34** — Optimise in groups, each with a randomised delayed control (grill G1–G8, product
  owner, 2026-10-12). Context: a shop optimising 3–5 products, one of them a best-seller, cannot
  tell a working lever from luck (platform algorithm, season, competitors). Cards are also chosen
  *because* a product just dropped, so before/after alone over-credits levers (regression to the
  mean). Not built yet; D33's per-cell quota is the delivery mechanism.
  1. **Group (G1A):** target metric × lever × channel, within one shop (e.g. "CTR · Ảnh bìa ·
     Thẻ sản phẩm"), matching D33's cells and D32's channels.
  2. **Control (G2A):** of the eligible products in a group, about 1/3 are drawn at random as
     the control and get their card 14 days later (a delayed holdout: no seller loses the card
     for good). Randomisation is the only design that removes both external shocks and
     regression to the mean. A stratification score (D35) may balance the draw; it never
     decides who is treated.
  3. **Waves (G3A):** a group launches within a ~3-day window and is measured at the same day 14
     for treatment and control.
  4. **Verdict (G4A, relaxed):** difference-in-differences of the median per-product change
     (treated vs control), bootstrap interval, worded with D31.7 ("Thay đổi rõ / Có thể thay
     đổi / Trong dao động"). A verdict needs ≥ 3 treated + ≥ 2 control products and is labelled
     "Sơ bộ"; from ≥ 5 + ≥ 3 the label is dropped. Fewer: "Chưa đủ cơ sở".
  5. **Assignment, not approval (G5A):** the primary result is by assignment (intent-to-treat,
     whether or not the seller approved); approved-only is a secondary view.
  6. **Small shops (G6A):** a shop too small for a group shows "Chưa đủ cơ sở" with the
     cross-shop result for the same metric × lever ("Ở các shop tương tự, đòn bẩy này: +x %").
  7. **Learning (G7A):** every group result, from every shop, goes to a lever-effect table;
     once a metric × lever has ~10 groups, that table replaces the fixed ranking weights
     (e.g. D30.2's 1.5× listing boost).
  8. **Who sees it (G8A):** Ops sees groups, controls and intervals; the seller sees one plain
     sentence ("Nhóm 6 sản phẩm đổi ảnh bìa: lượt nhấp tăng khoảng 7 % so với các sản phẩm chưa
     đổi").

- **D35** — Buyer simulation with AI agents before the real A/B test (grill G9–G14, product
  owner, 2026-10-12). Simulated buyers get the direction right more often than the size, and
  cannot reproduce the platform's distribution, so simulation never replaces D34's control.
  1. **Role (G9A):** score each product's headroom per cell, pick the best of 3–4 variants for a
     card, and stratify D34's control draw. The real A/B test stays the judge.
  2. **Cells:** CTR · Thẻ sản phẩm (a shuffled grid of ~12 cards: the shop's and competitors'
     cover image, title, price, rating, sold) and CTOR (a product page: images, description,
     price, sampled reviews → buy or not, with a reason) first; AOV (quantity choice) later;
     Video weak; Lượt hiển thị and LIVE are not simulated.
  3. **Personas (G11A):** built from aggregate audience data and from the reviews of the
     product and its competitors (needs, purchase criteria, objections from 1–3★ reviews, usual
     spend), 8–10 archetypes per category mixed by their review share. Never from an
     individual buyer's data; reviewer identities are dropped at collection.
  4. **Competitors (G12A):** the shop's other products plus top sellers in the same category
     (stored data or FastMoss).
  5. **Randomisation:** grid order, variant order and blind labels shuffled per call with a
     logged seed; an A/A arm (the original shown twice) measures the simulation's own noise,
     and a difference counts only beyond it.
  6. **Trust (G13A):** at first the score only picks variants and stratifies; it ranks cards
     only after ≥ 10 groups show a rank correlation ≥ 0.3 with real D34 results.
  7. **Pilot (G10, G14):** client shop A (TikTok Shop) and client shop B (Shopee), 10 products each, 50
     personas, grid 4 variants (original, Juli's proposal, 2 alternatives) + page 2 variants,
     GPT-5.4 nano. A cost estimate is printed and confirmed before the run, with a hard stop.
     Inputs and results stay outside the repo (shop data and reviews are never committed). The
     report compares the simulation with Juli's proposals (win rate with interval, headroom
     rank vs Juli's card choice, reasons), and gains a "real result" column at client shop A's day 14.

- **D36** — A model-free buyer simulator: a calibrated choice model run as Monte Carlo (grill
  H1–H7, product owner, 2026-10-13). The LLM simulation (D35) is costly per call; this one runs
  thousands of visits for free and learns after every run. Not built yet; prototype offline.
  1. **Model (H1A):** a discrete-choice (logit) model over card and page features: utility =
     persona weights × features + position effect + Gumbel noise → click; a page model →
     order. Interpretable and fit for little data. A machine-learning model (e.g. gradient
     boosting) replaces or augments it only once enough labelled outcomes exist.
  2. **Learning sources (H2A):** real per-product metrics (a shop's impressions / clicks /
     orders, or public category sales shares) calibrate the baseline; D35's LLM runs label the
     effect of text variants (distillation); D34 group results are the judge and update the
     weights after every wave.
  3. **Text → features (H3A):** rules and per-category lexicons (keywords, numbers such as
     volume / pack size, claimed benefits, review aspects such as delivery, taste, packaging,
     price); an LLM may draft a category's lexicon once, after which everything runs without AI.
  4. **Runs (H4, early stopping):** visits are simulated in batches of 200 over draws of the
     model's uncertain weights; after each batch the estimate (CTR / CTOR per variant and its
     interval) is compared with the previous one, and the run stops when it moves less than a
     tolerance for 2 batches in a row (patience) or at a ceiling. The variant search stops the
     same way: when new variants no longer beat the best one beyond the simulation's noise.
  5. **KPI (H5A):** the predicted range goes into `kpi_target(predicted=…)` (D30.3): it may
     narrow the [1×, 3×] band clamp, never widen it.
  6. **Where (H6A):** a prototype in the local pilot folder next to D35, compared with it;
     moved into the backend only after it meets G13 (rank correlation ≥ 0.3 with real results).
  7. **Validation (H7A):** calibrate on 2/3 of the products, predict the held-out 1/3; backtest
     past title changes where they exist. Calibration can use a public category scrape (≈200
     listings with price, sold, rating, badges, position) instead of one client shop; public
     pages carry sales but no impressions or clicks, so that calibration fits sales shares, and
     CTR / CTOR calibration needs a connected shop's analytics.

- **D37** — The product-card funnel simulator by shopper segment (grill I1–I7, product owner,
  2026-10-13). Scope: the product-card flow only; Video / LIVE later. Full design (rubric,
  model, data needs) is kept with the local pilot (`research/d37_funnel_design.md`); research
  notes (`vn_shopper_segments.md`, `funnel_model_evidence.md`) sit beside it.
  1. **Segments (I1, research-led):** four axes drawn jointly — spend archetype (Cimigo 2025),
     discovery mode (search / feed / shop-category), trust orientation, deal behaviour — plus
     traits (new vs returning, COD, hidden-fee sensitivity) and an FMCG overlay (stock-up,
     one-off trial, replenisher). Shares are priors with ranges, each labelled sourced or
     inferred; reviews never define segments.
  2. **Stages (I2A):** Chú ý (stop and look; a proxy, never the impression count, which the
     algorithm decides) → Bấm (CTR) → Chốt đơn (CTOR) → Số lượng (AOV).
  3. **Rubric (I3A):** each stage lists minimum requirements (1 point each) and "better" levels
     (+1 each), measured by rule from data where possible and by fixed yes/no AI questions
     otherwise; points sum per criterion group (0–1). The AI never decides click or order.
  4. **Model:** per-stage logit, one weight per criterion group (4–6 parameters per stage),
     a fixed position offset, segment deviations shrunk to the shared weights (hierarchical);
     the click stage is a multinomial choice in the grid with a "no click" option; AOV is a
     choice among the order options actually on the page.
  5. **Reviews (I4A):** a separate feature R per stage (card stars / count / sold; page aspect
     sentiment by true star mix), its contribution capped at 10 % of the stage's utility range;
     every run has a review-blind and a review-on arm; the cap and weight update after each
     real A/B wave (D34).
  6. **Proposals (I5A):** labelled "không phụ thuộc đánh giá" (listing facts) or "phụ thuộc
     đánh giá" (answers review objections) and reported apart, in both arms.
  7. **Guards (I6A):** rubric per category frozen before a run and versioned; parameters
     versioned; calibration / hold-out split fixed by product-id hash and locked; every run
     writes a manifest (code commit, rubric and parameter versions, category, data hash,
     seeds, split, stopping, cost, validation).
  8. **AOV (I7, revised):** only observable inputs — pack options and unit prices, buy-more
     tiers, combos, free-ship and voucher thresholds, shipping fee by quantity, purchase
     limits — and an effective price per customer type (list price minus the vouchers that type
     can use: new buyer, follower, platform-funded, Mall). Research found no per-user list-price
     personalisation, only vouchers.
  9. **Data needs:** third-party data for 3 categories × ≥ 150 products from ≥ 40 shops (≤ 10
     each), 90 days daily (prices, promotions, free ship, units / GMV by day and by channel if
     available, rating, reviews, listing attributes, Mall, SKUs) + ≥ 50 reviews per product;
     CTR / CTOR need first-party analytics: ≥ 15 connected shops, ≥ 300 products with ≥ 800
     product-card impressions / 30 days (CTOR: ≥ 150 clicks).

- **D38** — Iterative variant optimisation with simulated buyers (grill L1–L3, M1–M5, product
  owner, 2026-10-13). Context: the grid design counted rare clicks and could not separate
  variants (an A/A pair differed 2×); the pairwise design fixed that (A/A within 1–2 points) and
  showed, pooled over 10 products, buyers prefer Juli's description (60–67 %) but the original
  card (≈ 40 % chose Juli's), mostly because Juli's "less text" cover dropped the original's
  promotion banner.
  1. **Measurement (L1A–L3):** forced-choice pairwise comparisons (card pair, page pair, A/A),
     sides randomised, labels blind, both review arms; results are preference shares with
     intervals and the personas needed to conclude. Simulated absolute CTR / CTOR are never
     reported as predictions; real rates come from the calibrated model (D37).
  2. **Search (M1A):** champion–challenger rounds; challengers get personas by Thompson
     sampling; stop after 2 rounds with no challenger beating the champion beyond the A/A noise,
     at most 6 rounds. The card starts from the original, the description from Juli's version.
  3. **Challengers (M2A):** each changes exactly one tagged component of one lever, so wins
     accumulate as component knowledge per category and platform.
  4. **Anti-overfit (M3A):** the final champion must also win on a held-out persona panel, in
     both review arms, and with a second model as judge, before it becomes a card proposal;
     the real test stays D34.
  5. **Scope (M4A):** title (cover kept), cover choice among the shop's own images, cover with a
     price / promotion / voucher overlay that is actually running (rendered as a still with
     Remotion in juli-content-engine), description. Combos are out of scope; no generated
     imagery and no claim or promotion that is not real.
  6. **Budget (M5A):** ≈ $0.4–0.8 per product with early stopping and bandit allocation, a hard
     cap per run.

- **D39** — Metric-first trigger, group proposals with simulated group tests, and D34 in the
  card system (grill N1, O1, O2, product owner, 2026-10-13). Context: Client shop A's best sellers got
  no card because D29 opens a card only when GMV drops beyond its band; a product whose CTOR fell
  20 % while impressions rose 25 % kept GMV flat and was never proposed.
  1. **Metric first (N1A):** a card is proposed when ANY funnel metric (Lượt hiển thị, CTR, CTOR,
     AOV) drops beyond its own band (on its channel, D32), even when GMV holds. Candidates are
     ranked by the GMV that metric alone costs, from the D29.2 decomposition. Best sellers are
     included. D29.4 (one metric per product at a time) stays. For products with no metric
     drop, a "growth" branch is opened only by a simulated winner (D38) — Độ tin cậy Thấp,
     target 1× band.
  2. **Simulated group test (O1A):** one change (e.g. "pack size in the first 20 characters of
     the title") is applied to every product of a group (metric × lever × channel) and compared
     pairwise per product; pooled into a group effect with an interval and the spread across
     products. Only a change that wins clearly at group level becomes a group proposal.
  3. **D34 in the card system (O2A, fast track P30):** cards grouped by metric × lever ×
     channel; ≈ 1/3 of eligible products drawn at random as a delayed control (card 14 days
     later); a group launches within ≈ 3 days; verdict by difference-in-differences ("Sơ bộ" at
     ≥ 3 treated + ≥ 2 control); Ops sees the detail, the seller one sentence.
  4. **Implementation notes (fast track P30, 2026-10-13).**
     - *N1A:* `optimize_product/metric_trigger.py`. A metric "drops" when its adaptive-window mean
       (D29.1, `min_events` kept) on the lever's channel (D32 `kpi_window`: Lượt hiển thị / CTR on
       Thẻ sản phẩm when it has enough data, CTOR / AOV all-channel) is below the same-length window
       before it by more than 1 × the combined band (D31.7, as the GMV gate). Its GMV cost per day =
       GMV now × (e^(−c) − 1), c = the metric's D29.2 log term on that channel; a product keeps its
       costliest metric (D29.4); ranking value = cost × the D30.3 factor × reason penalty × lever
       weight (as before), stability only breaks ties. GMV read product-wide says "held" (and by
       which rising metric) or "fell" in the seller copy. Skip reason `d39:no_metric_drop`; S28B
       still needs GMV not fallen and no metric drop. Per-shop tunable `diag_trigger`
       (`metric_first` default, `gmv_first` = the D29.2 path unchanged), Ops → Chẩn đoán & KPI →
       "Điều kiện mở thẻ". Growth branch: `growth_candidates()` returns nothing (TODO D39.1). With 4
       metrics tested at 1 × band, noise opens more cards than the GMV gate did (client shop A-like
       fixture: 2 instead of 1).
     - *O2A (D34 in the card system):* `action_cards/card_groups.py`, migration `089_card_groups`
       (`card_groups`, `card_group_members`, RLS, juli_app SELECT/INSERT/UPDATE). Key =
       `metric|lever|channel` from the card payload. Run inside the emission budget after the
       cooldown / Ops filters: ≥ 3 drafts of one key from distinct products not in a group of that key
       launched in the last 44 days (a released control is never held twice) → a group (launch = shop day, release = launch + 14, `secrets` seed stored), arms =
       sorted ids shuffled by `random.Random(seed)`, the first round(n/3) (≥ 1) control; control
       drafts suppressed `group_control` until release; treated drafts first during 3 days; the
       budget (D24.21 slots or D33 quota) still caps. Day 14 = newest analytics day ≥ launch + 13:
       per product the target metric on the group's channel, 14 days from launch vs 14 before
       (`measurement.window_totals` / `channel_rows`), ≥ 7 days each; verdict = median treated −
       median control (points of %), 80 % bootstrap interval (2,000 resamples, the group's seed),
       strength by D31.7 against the interval's half-width; "Sơ bộ" ≥ 3 + 2, none ≥ 5 + 3, else
       "Chưa đủ cơ sở" without numbers; approved-only secondary. Ops: `GET /v1/ops/shops/{id}/groups`
       and "Nhóm thử nghiệm (đối chứng chậm)" in Cài đặt shop. Seller: `card.group_result`
       ("Kết quả nhóm") on cards of the same key once their latest group has a verdict. Tunable
       `card_groups` (unset = follows `card_quota_mode`; off = the budget never calls the group
       code). Not built: D34.6 cross-shop result for small shops, D34.7 lever-effect table,
       late joiners (a draft arriving after launch joins a new group only when 3 such drafts
       of its key are waiting together; otherwise it surfaces as before, ungrouped).

- **D40** — Learning levers from little data (grill R1–R8, product owner, 2026-10-13). Context:
  v0.1 found no stable lever on a one-shot cross-section; client shop A's ~60 days of daily first-party
  data (impressions, clicks, orders, GMV by channel) were not used for lever effects.
  1. **Denoise first (R1A):** empirical-Bayes beta-binomial shrinkage of per-product CTR / CTOR
     toward the category, in proportion to each product's events, before any modelling.
  2. **Within-product variation (R2A):** a panel model with product and day fixed effects on
     Client shop A's daily data, so a lever is learned from a product's own changes (price, promotion,
     cover / title edits) rather than from differences between products; the same frame takes
     TikTok snapshot differences when they arrive.
  3. **Borrow strength (R3A):** hierarchical Bayes — shared effect + category and platform
     deviations shrunk to 0 — with priors from the D37 research and the simulated pairwise
     results, updated after each real A/B wave (D34).
  4. **Few, relative features (R4A):** a domain-chosen pool of ≈ 10–12 candidates expressed
     relative to the niche (price vs niche median, shown discount / price banner, pack stated,
     social proof shown), with sign constraints; selection by stability selection and a
     sparsity prior (horseshoe) down to 3–5 per stage; the rest only for checks.
  5. **Easier targets (R5A):** rank within niche (pairwise / learning-to-rank) or ordinal tiers;
     ordinal regression on Shopee's "k+" sold buckets.
  6. **Simulation as weak labels (R6A):** simulated pairwise outcomes enter with a low weight
     (start ≈ 0.1 of a real observation), recalibrated from real A/B agreement.
  7. **Design the next experiments (R7A):** the next A/B is chosen where the model is most
     uncertain about a lever with the most GMV at stake (bandit / optimal design).
  8. **Small-data evaluation (R8A):** GBM only as a benchmark; leave-one-shop-out and
     bootstrap; a lever counts as learned only when its sign is stable across folds, its
     interval excludes 0 and the simulation agrees in direction.

- **D41** — Acting on the D40 v0.2 / v0.3 results (grill T1–T9, product owner, 2026-10-13).
  Context: v0.2 / v0.3 (`juli-sim-pilot`, private) learned no lever; client shop A's CTR drifts ≈ ±15 %
  a week with nothing changed (σ week 0.15); per-product CTOR is mostly noise (91 % shrink);
  the D39.3 verdict on a 4 + 2 group raises a false alarm 18 % of the time. Findings with their
  re-measure triggers live in the pilot's `research/findings_ledger.md`; gift-with-purchase
  (negative within client shop A, 2 windows) is parked by the owner.
  1. **Targets unchanged until D34 #1 (T1C):** the KPI target keeps the D29 band clamp; the owner
     lowers `kpi_max_band_mult` 3 → 2 in Ops.
  2. **Shrink before the trigger (T2A, P31):** per-product CTR / CTOR are shrunk toward the
     category (empirical-Bayes beta-binomial, by each product's events) before the D39.1
     metric-first comparison with the band; tunable in Ops to switch off.
  3. **Stricter group verdict (T3A, P31):** 90 % interval instead of 80 %; a permutation test
     over the random assignment when control < 5; adjust each product's change by what its
     previous 14 days predicted (CUPED-style). "Sơ bộ" only when the group's own simulated
     false-alarm rate ≤ 10 %, otherwise "Đang đo"; checked with the v0.3 power simulator first.
  4. **D34 #1 = price-banner cover (T4A):** every eligible client shop A product with a real promotion
     (≈ 26, ≈ 17 treated + 9 control by the group's draw), 28 days, rule 3; purpose = calibrate
     the simulator (pre-registered), secondary = the lever. Covers rendered with Remotion; the
     owner uploads them; treated covers stay fixed for the 28 days.
  5. **Simulator fixes before D38 (T5A):** cards named X / Y, the persona notes price, sold and
     promotion of both before choosing (left-pick 69 % today); description dropped from the
     simulator (split-half −0.33); D38 runs on title and cover only, after an A/A + position
     check (left < 58 %, A/A ≈ 50 %) the owner approves.
  6. **Feature audit (T6A):** Shopee delivery (−11 %) and pack value (−6 %) re-checked with
     shop-size / unit-price controls; kept as "dig deeper" if the sign survives, fixed if a bug.
  7. **No model numbers for client shop B / Shopee cards (T7A):** within-niche pairwise accuracy 50 %;
     cards use rule diagnostics and group tests only; the model is used at niche / shop level;
     reopen when within-niche pairwise accuracy > 58 %.
  8. **Next data (T8A):** FastMoss snapshot 2 ≈ 2026-10-20 (same 46 keywords); join client shop A's
     channel impressions with its video / live posting days (C3); niche cover images for C6,
     each download approved by the owner.
  9. **Visual distinctiveness on TikTok (T9A):** simple local image features first (colour
     distance to the niche's average cover, contrast / saturation, text-or-banner area) in the
     TikTok hierarchical model within keyword; only if there is a signal, a local image
     embedding (download approved by the owner) and a "contrast with niche" cover as a D34 #2
     candidate, read by shopper segment (simulation: discovery shoppers chose the banner cover
     73.6 % / 63.3 % vs specific-need 66.2 % / 56.2 %).
  10. **Implementation notes (fast track P31, 2026-10-13).**
      - *T2A:* `optimize_product/shrinkage.py`. Per product and window (now / the same-length
        window before, on the metric's D32 channel) CTR = clicks / impressions and CTOR = orders /
        clicks are replaced by the posterior mean (s + α) / (n + α + β) before the D39.1 1 × band
        comparison. α, β by method of moments over the shop's products of the same category, same
        channel and calendar window: m = Σs / Σn, τ² = (Σ n_i (p_i − m)² − (k − 1) m (1 − m)) /
        (Σn − Σn_i² / Σn), κ = m (1 − m) / τ² − 1 clipped to [1, Σn] (κ = Σn when τ² ≤ 0); a
        category with < 5 products uses the shop-wide prior (≥ 3 products, else raw). The band,
        GMV cost, ranking, KPI and copy keep the raw values; the card's
        `diagnosis.metric_trigger.drops[].shrinkage` records both rates and priors. Tunable
        `kpi_shrinkage` = `on` (default) | `off` in the D29.11 team row; Ops → Chẩn đoán & KPI →
        "Lọc nhiễu CTR / CTOR". Not on `gmv_first`.
      - *T3A:* `action_cards/group_stats.py`, called by `card_groups.build_verdict`. 90 % (p5–p95)
        bootstrap interval; with < 5 controls the change counts only if an exact permutation test
        over the assignment (every choice of the controls, ≤ 20 000, else 10 000 random) gives
        p ≤ 0.10 for median treated − median control AND the bootstrap grade is not noise. CUPED
        on the log scale: θ = pooled slope of ln after on ln before over all the group's products
        (clipped [0, 2]; 1 with < 3 products or no spread), adjusted change = e^((y − x̄) − θ(x − x̄))
        − 1; θ = 1 is the plain change. False alarm: 500 replays (seed = the group's) of the whole
        rule on the group's own no-effect pairs, permuted (fallback: arm-centred changes); rate
        above the gate → label "Đang đo", no strength, no seller sentence (applied to full
        verdicts too: a weaker result never gets a stronger label). Stored per comparison
        (`false_alarm`, `test`, `permutation`, `rule_strength`), at the verdict top
        (`false_alarm`, `cuped`, `null_pool`, `checks`) and in `GET /v1/ops/shops/{id}/groups`
        (`false_alarm`). No migration (verdict is JSON).
      - *T3.1 (owner, 2026-10-14, after the v0.3 power check of the P31 rule,
        `juli-sim-pilot/v03/results/20261013-191329-p31-power`):* the gate is a flat
        `FALSE_ALARM_MAX` = 15 % (no Monte-Carlo margin). At 17 + 9 × 28 days the first gate
        (10 % + 1.7-point margin ≈ 11.7 %) left 27 % of groups in "Đang đo" for good; at 15 %
        12 %, while the rule's real false-alarm rate stayed ≤ 9.6 % in every design (4+2, 5+3,
        5+5, 4+6, 17+9; 14 / 28 days). "Đang đo" is re-gated every 7 days (day 21, 28, … up to
        day 56) with the latest data: the comparison stays on days 0–13, the null pool = every
        member's pre-period pair (days −28..−15 vs −14..−1) + every control member's consecutive
        14-day pairs from day −14 that end before the seller approves its released card (−14..−1
        vs 0..13 at day 14; + 0..13 vs 14..27 from day 28) -- no lever ran on an untouched
        control, so they are no-effect by construction and the pool grows as data accrue.

- **D42** — Shopee ISV resubmission: a reviewer trial account (grill, product owner,
  2026-10-14; full record in `main`'s `docs/adr/109-shopee-isv-resubmission-reviewer-trial-account.md`,
  merged as #2134 before this branch's D4/ADR-109 numbering was noticed — that file is
  renumbered when this branch merges back). Context: Shopee rejected the Third-party Partner
  Platform profile — "unable to identify the actual service you provide via Test URL". Shopee
  §3.2 (open.shopee.com/developer-guide/12) wants a live product whose **existing** ecommerce
  integration is identifiable via a **trial account** with all features enabled; Platform Partner
  Rules §4 (developer-guide/34) penalise services that differ from the submitted description. A
  reviewer who signed in on demo.app-juli.com got a fresh account with no shop → the P13 sample.
  1. The reviewer sees the **live TikTok Shop integration**; Shopee is presented as the
     integration being applied for. No Shopee connection is built before approval.
  2. **Email + password** sign-in for reviewer accounts (the form asks username / password; a
     reviewer cannot receive our OTP). Accounts are created by the team — no password sign-up.
     Google and email-OTP sign-in for sellers are unchanged.
  3. The reviewer reads **client shop A, masked** (D25.6 / ADR-038 aliases: shop name, ids, titles;
     real magnitudes) through the real read path — Trang chủ, Phân tích, Quyết định.
  4. **Approval and execution are simulated and never reach client shop A.** The reviewer walks
     Duyệt → Thực thi and sees the change that would be sent, labelled as a trial
     simulation. The guarantee is server-side (a reviewer session cannot reach any executor,
     TikTok write or write-capable credential), proven by a test that fails on any write
     attempt for a reviewer session — hiding buttons is not the guarantee. Same spirit as
     D25.3's "all writes blocked".
  5. **One reviewer account per platform, expiring**: role `reviewer`, e.g.
     `shopee-review@app-juli.com`, default lifetime **30 days**, renew / revoke by the team,
     every reviewer session audited per platform.
  6. Public pages say Shopee's status honestly: landing names Shopee **in text** as
     "đang tích hợp qua Shopee Open Platform"; `/privacy` and `/terms` replace "Shopee support
     is in development…" with a Shopee section (which data, why, retention, Shopee's Data
     Protection Policy; effective when a seller connects a Shopee shop).
  7. Services Information text: English prose + numbered reviewer steps, no video, kept in
     `fasttrack/` for reuse by later platform reviews.
  8. TLS already meets Shopee's bar (SSL Labs A+, TLS 1.0/1.1 refused, HSTS 6 months, nosniff;
     verified 2026-10-14). Never crawl Shopee (Rules §3).

  **D42 amendment (owner, 2026-10-15)** — amends decision 3. The Shopee ISV rejection was about
  the product page and the trial sign-up, not the data, so the partner reviewer uses the
  **sample shop** ("Cửa hàng Mẫu Hoa Mai", the demo's P11/P13 no-network sample) instead of
  Client shop A. `REVIEWER_SHOP_ID` is **optional** and is **not** set in production: unset, a valid
  reviewer session gets `GET /v1/reviewer/me` → `{reviewer: true, platform, expires_at, shop:
  null}` (no more 503), `/v1/shops` → `[]`, every shop-scoped route 403; the demo then shows
  Trang chủ / Phân tích / Quyết định over the sample fixtures under the reviewer banner ("dữ liệu
  mẫu"), no connect / invite / upload entry, and Duyệt → Thực thi as the same labelled
  simulation ("Mô phỏng · không gửi tới TikTok"), computed in the browser, nothing sent. Set,
  the client shop A pin + mask of decision 3 applies unchanged. Decision 4's server-side guarantee
  (allowlist, write barrier, no-write proof) is the same in both modes. (P32-D)

  **D42 amendment 2 (owner 2026-10-15): all features simulated in sample mode.** Shopee's ISV
  criteria ask for a trial account with "all features enabled for Shopee testing"; with only
  Duyệt usable the reviewer saw mostly disabled controls. In sample mode (no pin) **every** seller
  write is usable as a visible simulation computed in the browser over the sample fixtures, on one
  in-memory store kept for the browser tab (a reload, sign-out or "Đặt lại dữ liệu mẫu" starts it
  over): Từ chối with its reasons; Duyệt → Thực thi, then "Theo dõi lượt chạy (mô phỏng)" into the
  sample run — consent with "Sửa nội dung trước khi áp dụng", the cover-photo step, the Seller
  Center step, content cards "Juli soạn · bạn làm" (Soạn lại / Dùng / Tôi đã đăng, canned
  drafts); the run timeline; Đo lường with a day-7 / day-14 "tua nhanh"; Hoàn tác; Quy tắc
  (Quyết định and Cài đặt, same store); "Phân tích video" (the file is never read or sent — a
  canned analysis is shown). Labels: "Mô phỏng · không gửi tới TikTok", settings "Mô phỏng ·
  không lưu". Still hidden for a reviewer: connect / disconnect shop, invites, ops. The pinned
  (client shop A) mode is unchanged (read-only, API simulation). No backend change: in sample mode the
  demo calls no shop route at all, so the allowlist and write barrier are untouched; the only
  request of a reviewer session is `GET /v1/reviewer/me` (proved by `reviewer-all-features.test.tsx`).
  (P32-E)

- **D43** — app-juli.com as a business site that passes ISV review and indexes cleanly (grill,
  product owner, 2026-10-15). Inputs: an SEO expert's review (recording 2026-10-14: site too
  small, product page ~700 words and URL `/product` not descriptive, missing canonical, homepage
  should present the company while product pages sell, a demo on a subdomain must be noindex,
  heavy JS, needs a blog of long well-structured articles with internal links, Base.vn as the
  local benchmark); PageSpeed mobile 2026-10-14 (Perf 93, A11y 96, BP 100, SEO 100; LCP 2.9 s,
  SI 4.1 s; image delivery 71 KiB, legacy JS, unused JS, images without width/height, one
  contrast failure; no CrUX field data); index audit (robots + sitemap present; no canonical, no
  OG, no JSON-LD, no lastmod; demo.app-juli.com indexable); benchmark of 18 SaaS sites.
  1. **IA**: `/san-pham` (overview) + `/san-pham/phan-tich-shop`, `/san-pham/de-xuat-va-thuc-thi`,
     `/san-pham/do-luong-gmv`, `/ket-noi/tiktok-shop`, `/blog`; `/product` → 301 `/san-pham`.
  2. **Homepage = company + product overview**: H1 states the service in one sentence; marketplace
     strip (TikTok Shop live via Open API, Shopee "đang tích hợp", D42); three capability blocks
     linking to the product pages; how it works; data safety; who it is for; price "từ 500K" +
     FAQ; company identity. Detailed selling lives on the product pages.
  3. **Proof = transparency only**: method, labelled sample data, data commitments, company and
     team. No case study, no testimonial, no invented number until real customers exist.
  4. **Capability pages ~2,500 words each** (overview ~1,500), H1 → H2 → H3, one real UI
     screenshot per H2 (sample data, labelled), AVIF/WebP with width/height, FAQ.
  5. **Technical SEO**: unique title / description, absolute self canonical, OG + Twitter (1200×630
     image), JSON-LD Organization (address, MST 0319617654, ContactPoint) + WebSite everywhere,
     SoftwareApplication + Offer (500000 VND) on product pages, FAQPage only where an FAQ is shown,
     BreadcrumbList on inner pages, Article on posts; sitemap with lastmod; **demo and ops
     noindex** (`X-Robots-Tag` + meta; robots.txt keeps them crawlable so noindex is seen);
     PageSpeed fixes. Target mobile LCP < 2.5 s, Performance ≥ 95.
  6. **Hero video**: poster image (AVIF/WebP) with ▶; the video loads only on click
     (`preload="none"`); VideoObject schema.
  7. **Blog**: `/blog` index + 3 pillar posts of 3,000+ words — (1) TikTok Shop metrics
     (Hiển thị, CTR, CTOR, AOV) and how to read them, (2) optimising the TikTok Shop product card
     A–Z, (3) top tools for TikTok Shop sellers 2026 — drafted by Claude from internal knowledge,
     **owner approves before deploy**; then 2 posts / month. Internal links to product pages.
  8. **No social links** (no footer icons, no `sameAs`). **Vietnamese only** (no `/en`, no
     hreflang; privacy / terms keep their EN sections).
  9. Delivery: P33-A (technical SEO + shared helpers) first, then P33-B (homepage + overview),
     P33-C (capability pages), P33-D (blog) in parallel on top of A.
- **D43 additions** (owner, 2026-10-15, answers to P33-B's questions):
  1. **Hero video stays** as is; the caption "Số liệu trong video là minh hoạ" is enough. No re-cut.
  2. **The 3-month trial is real and free.** Every "Dùng thử miễn phí 3 tháng" CTA on app-juli.com
     (homepage hero, pricing, final CTA; `/san-pham` hero, pricing card, final CTA) goes to
     `SIGNUP_URL` = `/dang-ky`, an internal fast form page built by P33-F
     (`fasttrack/p33f-trial-signup`, with its thank-you page and backend); TikTok Pixel tracking
     stays on these CTAs. The thank-you page's "Tự kết nối shop ngay" opens the Demo at
     `/?dang-ky=dung-thu`, where the sign-in door reads "Đăng ký dùng thử miễn phí 3 tháng"
     (create the account with Google or email, then connect TikTok Shop; free 3 months, then from
     500.000đ/tháng; no payment card — verified: Juli has no payment integration, D28.4/D28.5).
     "Đăng nhập" stays for existing users; the partner password door (P32-A) is untouched. `/terms`
     §5 states the trial. No trial tracking or billing is built.
  3. **No seller disconnect button.** Public copy: to disconnect, the seller contacts Juli (email /
     `/contact`) and the Juli team disconnects the shop (Ops Admin "Huỷ kết nối", D25.13). No
     "revoke in Seller Center" instruction.
  4. **Keep** the old `public/media/juli-demo-poster-v1-*` files.
- **D43 additions — P33-F free-trial sign-up** (owner 2026-10-15: a fast sign-up form on
  app-juli.com and a backend that stores it; details below chosen by the P33-F agent, **PROPOSED**
  until the owner confirms 2, 3 and 5):
  1. `/dang-ky` (indexable) posts server-side through the landing's own `POST /dang-ky/gui` to the
     public `POST /v1/trial-signups` (no CORS change). `/dang-ky/cam-on` is noindex, out of the
     sitemap; "Tự kết nối shop ngay" opens `https://demo.app-juli.com/?dang-ky=dung-thu`.
  2. **Ops tab "Đăng ký dùng thử" needs Vận hành or Admin** (list and status change); Xem gets 403.
     Its responses are **not** buyer-PII-masked: D25.6 masks connected shops' buyers; a sign-up is a
     prospect who gave these details to be called back.
  3. **Retention (privacy text):** a sign-up that does not become a customer is kept at most
     12 months, then deleted; deletion on request within 30 days. No purge job yet (DEBT).
  4. `trial_signups` is `ops_only` (migration 091); the visitor IP is stored only as an HMAC.
     Limits: 5 stored sign-ups / IP / hour, 3 / e-mail / day, 120 site-wide / hour; honeypot hits
     are answered 201 and not stored.
  5. The landing forwards the visitor IP with a shared `TRIAL_SIGNUP_RELAY_KEY`; without it every
     sign-up counts against the landing server's own IP (5 / hour in total) — the owner must set it.

- **D44** — Public UI redesign (owner approved the mockups, 2026-10-15). Scope: every page of
  app-juli.com and the demo's sign-in / sign-up screen; NOT the demo app's inner UI. Research:
  3 agents (large SaaS marketing sites, SaaS auth screens, audit of Juli's pages and assets).
  Spec = the approved mockups, copied to `fasttrack/design/p34/*.dc.html` (canvas
  https://claude.ai/artifact/1jCTG7NxQP9fRP6Ur1o2nk; `/_blob/<id>` images there map to the repo
  files: bird-glyph, logo-wordmark, cap-* screenshots).
  1. **Type**: Be Vietnam Pro (Vietnamese-native) for the landing and the auth screen, actually
     loaded (today Inter is named but never loaded). h1 56/62 (mobile 34/41), h2 36–44, body 17/28;
     weight 600 headings / 400 body; letter-spacing never tighter than −2 % (stacked diacritics).
  2. **Colour**: ink `#121214` for primary buttons and headings; body `#4a4a52`; muted `#6b6b74`;
     hairlines `#ececf0`; alt sections `#fbfbfc`; screenshot backdrops `#f6f4f6`; pink `#f86ba5`
     is accent only (dots, the "Duyệt" step, one flourish), pink text only `#b0386a`; one dark
     band per page (pricing / final CTA). `packages/theme/tokens.css` stays byte-pinned —
     landing tokens live in the landing app.
  3. **Imagery**: real Juli UI screenshots (sample data, always captioned "Dữ liệu mẫu") in
     hairline / browser-chrome frames on a tinted backdrop, cropped to the point; mobile gets its
     own crops; block-built diagrams (funnel, 5 streams, 5-step loop); one line-icon set; the
     bird + dashed flight path as the single hero flourish. No stock photos, no invented numbers,
     no `hero-mascot.webp` (bakes in invented figures), none of the sales-video frames with figures.
  4. **Pages** follow the mockups: home (hero with product shot, marketplace strip, loop,
     zig-zag capabilities, data safety, audiences, transparency + company card, dark pricing band,
     FAQ, footer); capability pages (breadcrumb, split hero, framed shot, TOC + one image per H2,
     diagram, FAQ, next links, dark CTA); blog (featured + 3-up grid, flat tinted covers per
     category, no text in images, HTML-rendered covers also used as OG images); legal (720 px
     column, plain-language summary, numbered sections, side TOC → disclosure on mobile, VN/EN
     switch); `/dang-ky` (2-col form + "Sau khi bạn đăng ký" panel).
  5. **Auth screen** (demo): no app shell; one 400 px column; "Tiếp tục với Google" the only
     filled button, email OTP second, "Xem thử với dữ liệu mẫu" a link, "Tài khoản đối tác" a
     footer link to its own form; right panel with a product shot on desktop; trial variant
     (`?dang-ky=dung-thu`) = same layout, copy only; OTP 6-box entry with error / expired / resend
     states.

- **D45** — Putting the simulator research priorities into Ops (grill G1–G6, product owner,
  2026-10-16). Source: `~/juli-sim-pilot/research/funnel_priorities.md` (token-free segment
  funnel simulator v1 + research run `20261015-212942` + literature review). **Scope rule:**
  everything simulator-related lives in **Ops only**, for internal use and testing; the
  client-facing app is unchanged until the method is optimised and the owner decides to ship it.
  1. **Pack group (G1A):** a D34 group testing "add a 2× pack at −5 % per unit", run in parallel
     with the D34 #1 price-banner group on **different products**: 4 treated + 2 control among
     the busiest products, 4 weeks. The owner creates the SKU on TikTok; Juli never writes it.
  2. **Pack metric (G2A):** primary = AOV and items per order on **all channels**; product-card
     CTR is a guard (warn when it falls > 15 % even if AOV rises). The P31 group verdict gains
     AOV (90 % interval, false-alarm replay, pre-period adjustment). Research: all-channel order
     value SE 0.16 vs product-card GMV/impression 0.90.
  3. **Test selection (G3A):** pick the next group by knowledge gradient (6 simulated waves:
     loss vs true best 5.2 % → 3.2 %, vs 4.7 % for "top predicted"), only among proposals
     predicted no worse than the original; each group shows a one-line reason in Ops. The
     simulator suggests and the owner approves in Ops; backend selection only after 2–3 D34
     groups have results.
  4. **Drift floor (G4B):** Ops shows the weekly-drift floor of a group's 90 % interval
     (σ 0.15/week: 6 products × 2 weeks ±10.1 %, 26 × 2 weeks ±4.8 %) next to the impressions
     needed; no label, no gate.
  5. **New SKU prior (G5B):** the simulator gives a new pack option an attractiveness offset of
     −1 by default (2× pack: +15 % GMV/impression instead of +37 %), learns the real offset from
     the pack group by re-weighting posterior draws, and uses the nested quantity model
     (`--qty-nest`, nest 0.58 [0.33; 0.79]).
  6. **Pre-period adjustment (G6A):** in the same phase as item 2, Ops-only: groups with ≥ 15
     products use two pre-period windows (days −28…−15 and −14…−1; CTR variance −17 %, power at
     +40 % 58 → 70 %); groups < 15 use the plain change score (θ = 1), because the fitted θ made
     4+2 groups worse (SE 0.17 → 0.26). Applies to CTR, CTOR and AOV; re-run the P31 power check
     and keep false alarms < 15 %.
  10. **Implementation notes (fast track P36, 2026-10-16; branch `fasttrack/p35-sim-ops`).**
     Items 1, 2, 3 (Ops display only), 4, 6, 8; all Ops-only (migration `092_card_group_design`
     adds the nullable JSON `card_groups.design`).
     - *1 / 8:* Ops → "Tạo nhóm thử nghiệm" (`POST /v1/ops/shops/{id}/groups`, Operator, audited
       `card_group_create`): lever `pack_option` "Quy cách mới" (never a card), 3–60 shop products
       not in another group, seeded ≈ 1/3 control; optional "Chia tầng theo số đơn 30 ngày" =
       the busier half (rounded up) by all-channel 30-day SKU orders is `high`, the rest `low`,
       each drawn separately (3 + 3 → 2 treated + 1 control each, ≥ 6 products). The owner
       creates the SKUs on TikTok; Juli writes nothing there. No seller sentence for an Ops
       group; its products are never drawn into a card group; it is measured even with card
       groups off (`only_ops`).
     - *2:* every verdict gains `metrics` for AOV and items per order (items sold / SKU orders)
       on all channels, through the same `build_verdict` (90 % interval, false-alarm replay,
       pre-period rule). A group's `design.guard` (default on unless the primary is CTR) adds
       product-card CTR and `verdict.guard`: warning when treated − control < −15 points of %
       (`group_guard_ctr_drop`), point estimate only, worded "… dù AOV tăng …".
     - *3:* the one-line "lý do chọn thử nghiệm" (`design.reason`, ≤ 200 chars, `PATCH
       …/groups/{group_id}`, audited `card_group_reason`); selection itself not built (D45.3).
     - *4:* `group_design.drift_floor`: pooled z·√(2σ²/weeks/n) and difference
       z·√(2σ²/weeks·(1/n_t + 1/n_c)), σ = `group_drift_sigma` 0.15; traffic needed per arm for
       ±10 % (research `impressions_needed`; AOV in orders with order-value CV 0.6), with and
       without drift; shown under each group, no label, no gate.
     - *6 (amended by D47.1):* `group_stats.adjust_changes`: < `group_two_window_min` (15)
       measured products the P31 fitted θ (one window; θ = 1 was built first and dropped after
       the power check);
       from 15 OLS on ln(−14..−1) and ln(−28..−15) (θ₁ ∈ [0, 2], θ₂ ∈ [−1, 1]); from 15 without
       the earlier window the P31 θ. The replay's pool entries become triples when the window
       before is known, so the gate runs the same rule. **Scope:** a card-drawn group's primary
       verdict (behind the seller's "Kết quả nhóm") keeps the P31 rule so the client app does not
       change; its D45.6 reading is stored beside it (`verdict.ops_rule`) and shown in Ops.
       Ops groups and every extra metric use D45.6. Power check: see LOG (P36).

- **D46** — Product polish on app-juli.com (owner, 2026-10-16, Vietnamese request, paraphrased):
  1. **Header "Sản phẩm" is a dropdown** (SaaS-style, small): Tổng quan sản phẩm (`/san-pham`),
     Phân tích shop, Đề xuất và thực thi, Đo lường GMV, each with a one-line description. A
     disclosure button (`aria-expanded` / `aria-controls`, Escape returns focus, click outside and
     route change close it); the four links are always in the server HTML (hidden by CSS, so they
     stay crawlable); on phones the menu shows "Sản phẩm" as an expandable group. "Kết nối TikTok
     Shop", Blog and Giới thiệu stay top-level.
  2. **`/san-pham` hero gets a framed product screenshot** in a two-column hero (stacked under the
     copy on phones), captioned "Dữ liệu mẫu", **not** prioritised: on mobile the H1 is the LCP and
     an eager hero image regressed LCP 2.5 s → 3.4 s (P34 LOG). The same shot is not repeated
     lower on the page.
  3. **"Vòng làm việc" is a compact 5-step stepper** (number + icon, 1–3 word title, one short
     line each). Facts stay as P34-C corrected them (five traffic sources; at day 7 Juli *asks*
     whether to revert when a guarded metric leaves its band; comparison with similar unchanged
     products is being tested); the longer explanations live on the capability pages.
  4. **No em dash "—" in visible copy** (page text, alt text, `<title>`, meta / OG text, JSON-LD
     names): a comma where it reads naturally, otherwise ":" or a rephrase. `<title>` suffixes
     use " | " ("Phân tích shop | Juli AI"), never a comma. En dashes in ranges ("7–14",
     "trước–sau") stay. Code comments, CSS, READMEs and docs are not copy and are untouched.
     **Exception: `/privacy` and `/terms`** (incl. `privacy-policy-english.tsx`,
     `legal-template.tsx`) are left word-for-word as they are, because their text must match the
     signed contract and the legal markdown (memory: legal docs sync); a dash change there goes
     through the contract first.
  5. **Owner follow-up (2026-10-16):** (a) the `/san-pham` hero puts all its copy in one left
     column in reading order (eyebrow → H1 → intro → CTAs, left-aligned) with the framed shot in
     the right column, like the home hero; phones: copy, then image. The intro text is unchanged.
     (b) The homepage H1 becomes the owner's line alone, **"Trợ lý AI vận hành TMĐT: tìm chỗ cải
     thiện GMV."** (the old tail ", đề xuất cách sửa, đo kết quả." is dropped: the lead under it
     already says Juli finds, proposes and changes only after approval, and the shorter H1 no longer
     runs to 5 lines at 1440). "TikTok Shop" stays in the home `<title>` and meta description
     (unchanged). The P34 mockups in `fasttrack/design/p34/` keep the old H1 as the historical
     spec. (c) The home price card is not touched (fixed in 8c03c6a5).
  6. **Heading outline** (owner follow-up, 2026-10-16): the home marketplace strip's "Sàn Juli kết
     nối" is a label (`<p>` naming the strip region and its list), not an H2. Guard on every public
     page, both rendered (`__tests__/heading-outline.test.tsx`) and built (`check:seo`): exactly one
     H1 and it comes first, no skipped level, no empty heading, no heading inside the site header
     (incl. the dropdown), any nav, or the footer.
  7. **Positioning: TMĐT, not only TikTok Shop** (owner follow-up #3, 2026-10-16). Sentences that
     say what Juli AI *is* or *does* name e-commerce sellers ("nhà bán TMĐT"): /san-pham H1 and
     intro, "Juli AI là gì", audience line, about lead + company row, footer tagline, OG alt and a new
     OG image (`/og/juli-ai-default-v2.png`, v1 kept), VideoObject name, home / product / blog /
     signup titles and descriptions (which flow into SoftwareApplication JSON-LD), blog index lead.
     Accuracy (Shopee / TikTok partner rules): where a platform is named, only TikTok Shop is
     connected and Shopee is "đang tích hợp"; no other marketplace is named. "TikTok Shop" stays
     wherever the fact is TikTok-specific (connect page, Open API, OAuth, traffic sources, TikTok's
     formula, capability page titles / descriptions about TikTok data, the TikTok Pixel cookie text,
     blog posts about TikTok) and in the home and /san-pham `<title>` for search. `/privacy` and
     `/terms` unchanged (D46.4): /terms §2 "Juli AI là trợ lý giúp người bán TikTok Shop tăng trưởng
     …" now disagrees and goes through contract + md + site together. Outside the landing,
     `dictionary.md` `landing.footer.tagline` still reads "Trợ lý AI cho người bán TikTok Shop".
  7. **Generalise beyond client shop A (owner, 2026-10-16):** every simulator parameter carries a
     scope (platform / category / niche / shop / product); one shop's fitted values only set
     that shop's deviations, and a new shop starts from category / platform values. Each
     proposal type declares eligibility from product attributes (consumable vs durable, unit /
     pack structure, price vs niche, variants, order volume, platform); one lever type ≤ 40 %
     of a shop's suggested tests; a lever becomes a default only if its effect holds in ≥ 3
     categories of the cross-section; D34 results pool by lever type across shops with a
     between-shop variance (one shop = one draw). Checked by a leave-client shop A-out run.
  8. **Pack group membership (owner, 2026-10-16, option A):** the Ion Kiềm listings are split
     between the two groups so both have high-order products. Proposed (orders / 30 days):
     price-banner group keeps Ion Kiềm 450 mL (495) and 680 mL (153); the pack group pool is
     Ion Kiềm 300 mL (331), Ion Kiềm 1250 mL (229), Tinh Khiết 450 mL (32), Súc miệng 680 mL
     single (13), Canxi 12 túi (6), Xịt thơm 14 mL (8). Randomisation is stratified by order
     volume: high stratum (the two Ion Kiềm + Tinh Khiết) → 2 treated / 1 control, low stratum
     → 2 treated / 1 control. The owner confirms against the banner group already in Ops and
     creates the 2× SKUs on TikTok; the result is read for learning (90 % interval ≈ ±54 %),
     not as a firm verdict.
  9. **Priors follow the cross-section (owner, 2026-10-16, option A):** the leave-client shop A-out
     run (`funnel/results/generalise/20261016-112135`) found priors that the pooled
     cross-section (~2,400 listings) contradicts. Free ship: prior +0.20 → about 0; title
     volume: about 0 → about +0.16/SD; the quantity step for a new shop becomes more
     conservative (unit-price drop held in only 2/6 categories). Uncertainty stays wide, priors
     are versioned, and the change applies to the simulator and Ops only.

- **D47** — Follow-ups to D45 and the demo card lifecycle (owner, 2026-10-16).
  1. **Small groups keep the P31 θ (amends D45.6):** groups < 15 products go back to the
     fitted P31 pre-period θ; groups ≥ 15 keep the two windows. The P36 power check (500 reps,
     CTR) found θ = 1 lowered power (4+2 · 28 d 35 → 25 % at +40 %, false alarms ~7 % either
     way), contradicting research §4a (fitted θ worse for 4+2). Both readings are kept and
     re-checked against the first real D34 groups.
  2. **Demo sample data mirrors the real card lifecycle (Q1 A):** pending → Duyệt → running
     (run queued → running) → consent / waiting_external → completed → applied + measurement
     waiting → day 7 → final; declined consent or "Không thực hiện" → rejected + 7-day
     cooldown; Từ chối → rejected; revert → rejected; failed / cancelled / timed-out run →
     pending; 7 days untouched → expired; Seller Center / promotion runs with no recorded write
     stay running as in the real `_status`. Home and Phân tích sample views follow the same
     store.
  3. **Reviewer (Q2 yes; D42 amendments 1–2 unchanged):** production keeps the reviewer on the
     **sample shop** (REVIEWER_SHOP_ID unset, so client shop A's products are never shown). The reviewer
     shares the sample store, so item 2's lifecycle applies to the reviewer too; the pinned
     Client shop A mode is not changed. Sign-in stays D42.2: team-created **email + password**
     reviewer accounts, no OTP code needed.
  4. **Shopee connection status in Ops (Q3):** not needed now.
  5. **Cancelled / timed-out runs reactivate the card (owner, 2026-10-16, option A):** like a
     failed run today, a run that ends `cancelled` or `timed_out` puts its approved card back to
     `active` (clears `approved_at`), so the seller sees "Chờ duyệt" again instead of a card stuck
     on "Đang thực hiện"; the demo sample (P37) already does this.
  6. **Partner sign-in visible at the top (owner, 2026-10-16; amends D44.5):** the demo auth
     screen shows the "Tài khoản đối tác" entry at the top of the sign-in column (above the
     heading, clearly secondary to "Tiếp tục với Google"), so a partner reviewer finds it without
     scrolling; the footer link stays.
  7. **Simulation copy is short and shows no backend internals (owner, 2026-10-16):** every
     seller- and partner-reviewer-visible screen (the simulated Duyệt → Thực thi, the run
     timeline, the queue, the reviewer's page label, Đo lường's preview, Quy tắc, Phân tích
     video, the sample runs) shows no endpoint path, HTTP method, API operation or tool name,
     model name, output format, decision id, status code or internal "mã" wording. The label
     "Mô phỏng · không gửi tới TikTok" is the single simulation disclaimer per surface, with at
     most one short line beside it; the D42 amendment 2 promises are unchanged (every write
     visibly simulated and labelled, nothing sent). The sample's canned run text matches its
     product, and a run's chip follows its events (never "Trong hàng đợi" next to a waiting
     consent). Ops pages are internal and out of scope.

  **D47 implementation note (P37, 2026-10-16, branch `fasttrack/demo-lifecycle`).** Item 2 lives in
  `apps/demo/src/lib/quyet-dinh/sample-clients.ts`: each card keeps a desk status like
  `ActionCard.status` (active / approved / dismissed / expired) and the seller status is derived
  like `card_view._status` (approved → "Đã áp dụng" only when the latest run completed with a
  recorded write, else "Đang thực hiện"; active → "Hết hạn" 7 days after `surfaced_at`). Runs start
  `queued`; Từ chối, a declined consent, "Không thực hiện" (a wait it stops ends `cancelled` /
  `cancelled_by_seller`) and Hoàn tác (at its start, like `start_revert` + `close_card`) close the
  card with the 7-day cooldown; a failed / cancelled / timed-out run puts it back to "Chờ duyệt".
  Two sample-only seams reach what a click cannot: `advanceTime` (consent lapses after 4 h →
  `confirmation_expired`, external waits after 3 days → `external_wait_expired`, expiry) and
  `failRun`. The store is the tab-wide `lib/reviewer/sample-store.ts` (signed out, no shop and the
  sample reviewer); Quyết định re-reads it on every card change (`QdClients.subscribeDecisions`,
  sample only — the real clients are unchanged) and Phân tích reads its on-desk cards. Trang chủ has
  no card surface (signed in or sample), so nothing there changes. Item 3: no code beyond the
  shared store; the pinned client shop A `ReviewerSimulation` is untouched; the reviewer's only request is
  still `GET /v1/reviewer/me` (`reviewer-all-features.test.tsx`). Two readings differ from the real
  backend and are in DEBT (P37): the backend reactivates the card only for `failed`
  (`cancelled` / `timed_out` stay approved → "Đang thực hiện"; fixed by item 5, P38), and content runs record no write so
  their card stays "Đang thực hiện" after "Tôi đã đăng".

  **D47.5 implementation note (P38, 2026-10-16, branch `fasttrack/run-reactivate`).** One helper,
  `services/agent/card_reactivation.py::reactivate_card_for_ended_run`, is the only writer of
  `approved` → `active` (`approved_at` cleared) and runs for `failed`, `cancelled` and `timed_out`
  (`completed` and the waiting states never). Its callers are every terminal writer of a run:
  the runner's `JsonbConversationStore.persist` (seller / Ops `cancel_requested` →
  `cancelled_by_seller`, wall clock / iteration cap → `timed_out`, errors → `failed`), the worker
  crash handler (`failed`) and the reaper sink (consent lapse `confirmation_expired` → `cancelled`,
  `external_wait_expired` → `timed_out`, and `worker_lost` → `failed`, which until now did NOT
  reactivate — closed as part of "exactly like failed"). Seller declines are unchanged: Từ chối,
  "Không thực hiện" (consent step, or a lever-flow wait via `end_wait_by_seller` → `cancelled` /
  `cancelled_by_seller`) and Hoàn tác dismiss the card through `close_card` in the decline's own
  transaction, and the helper moves only an `approved` card, so a dismissed card stays dismissed
  (also when the reaper lapses a consent the seller already declined). Idempotent; the card must
  belong to the run's shop (read under the run's RLS scope; a mismatch is logged and skipped).
  `surfaced_at` is kept: a reactivated card older than 7 days is "Hết hạn" on the next read and is
  expired by the next emission-budget pass; a younger one counts as open again (it did not while
  approved). Logged as `action_card_reactivated_after_run`.

  **D47 implementation note (P40, 2026-10-16, branch `fasttrack/partner-top`).** Item 6 lives in
  `apps/demo/src/components/auth/auth-screen.tsx`: the entry view (shared by the plain and trial
  variants, so both get it; not the OTP or partner views) opens with one link above the h1, an
  outline pill (hairline #ececf0, white, no fill so "Tiếp tục với Google" stays the only filled
  control): muted lead "Đối tác thẩm định?" + pink action "Đăng nhập bằng tài khoản đối tác →" (arrow
  `aria-hidden`; accessible name "Đối tác thẩm định? Đăng nhập bằng tài khoản đối tác"). It shares
  the footer link's href and click handler (in-page `#doi-tac` when `renderPartner` is passed, i.e.
  `/auth/email`; else `/auth/email#doi-tac`). Keyboard order is now logo → partner entry → Google →
  email. Copy `AUTH_PARTNER_TOP_LEAD` / `AUTH_PARTNER_TOP_ACTION` in `lib/auth-screen-copy.ts`, CSS
  `.auth-partner-top` in `app/auth-screen.css`; at 390 px the pill wraps to two lines (radius 20 px,
  not 999, so it still reads as one control). The footer link stays. The ISV reviewer steps
  (`fasttrack/shopee-isv-services-information.md` step 1) now give the direct URL
  `https://demo.app-juli.com/auth/email#doi-tac` and the top link.

  **D47 implementation note (P41, 2026-10-16, branch `fasttrack/sim-copy`).** Item 7. The
  simulated Thực thi (`components/quyet-dinh/simulation-dialog.tsx`) drops the request line
  (`PUT /product/202309/products/{product_id} (update_product_listing)`, or "Không có lệnh ghi lên
  TikTok…") and the second disclaimer ("Không có thay đổi nào được gửi tới TikTok Shop. Không có
  tác vụ nào được tạo."); it keeps Thao tác / Sản phẩm and the Mục / Trước / Sau table and shows
  `change.note`, now one line per executor (`_NOTES` in `services/reviewer/simulation.py`, mirrored
  by `REVIEWER_SIMULATION_NOTES` in `lib/reviewer/copy.ts`; `juli_drafts` added — content cards had
  the Seller Center text). The response still carries `request` (contract p32 §4 unchanged); only
  the screen stops showing it. The "Sau" cell without a proposal is per executor
  (`_AFTER_DEFAULT`: a promotion says "Bạn áp dụng trên Seller Center", not "Juli soạn nội dung").
  Reviewer page label → "Mô phỏng · không gửi tới TikTok · chạy trên dữ liệu mẫu"; Đo lường "Xem
  trước kết quả đo:"; Quy tắc "· chỉ giữ trong phiên này"; Phân tích video "· tệp không được tải
  lên, đây là phân tích mẫu" (the duplicate hint "Mô phỏng: tệp không được tải lên." removed);
  signed-out notice "Dữ liệu mẫu · {shop} là shop minh họa · không ghi gì lên TikTok Shop.".
  Plain wording for TikTok's flags: the backend's `tool_completed_summary` (real runs) and the
  sample say "Mô tả quá ngắn" / "A, B, C và 2 lỗi khác" / "TikTok không báo lỗi nào" (was `Có mã:
  "…"` / "Không có mã chẩn đoán"); card "Xem thêm" "TikTok báo: “…”" (was "TikTok báo mã chẩn
  đoán"); content runs "Đã soạn và kiểm tra" / "Đã soạn kịch bản (bản N) · đã kiểm tra" (was
  "gpt-5.4-nano · đầu ra JSON schema · đã kiểm tra", backend `MODEL_STEP_RESULT` too); quick-scan
  tooltip without "công thức D22"; error lines without "(lỗi {status})"; Quy tắc helps without
  "API". Sample data: each listing card carries its own keyword line (MN-015 said "son lì, đỏ
  ruby"); the video card's rules read says "2 từ cấm" (the sample rules have two). Queue: `runPhase`
  answers "queued" only while the events show no tool or consent (a polled row could still say
  `queued` after the consent was up), and the sample store re-reads the run list when a run's
  status moves. Tests: `src/components/__tests__/sim-copy-p41.test.tsx` (5; the two chip tests fail
  without the fix), `test_reviewer_access.py` +4 (note per executor), updated pins in
  `reviewer-mode`, `reviewer-sample-mode`, `sample-quyet-dinh`, `quyet-dinh-p10`,
  `test_agent_tool_product_diagnoses.py`, `test_p14_content_flow.py`. Legacy pre-P10 routes
  (`/decisions/recommendations/*`, `/settings/workflows/*`, `lib/workflows/*`) are not linked from
  the current UI and were left as they are (DEBT P41).

- **D48** — Search-intent brand priorities on app-juli.com (owner, 2026-10-16: "áp 5 brand
  priorities lên trang", using the Semrush numbers). Evidence: Semrush Keyword Magic, database
  Vietnam, free plan (10 rows per seed, 10 requests/day), 2026-10-16. Volume / KD / intent:
  `gmv là gì` 4,400 / 21 / I; `gmv` 1,600 / 25 / I; `cách bán hàng trên tiktok shop` 1,300 / 28 / I;
  `bán hàng trên tiktok shop` 1,000 / 34 / I; `cách chạy quảng cáo tiktok` 1,600 / 22 / I;
  `tiktok shop` 135,000 / 40. No Semrush data (volume too small for the VN database, but present in
  Google autocomplete): phần mềm / quản lý / phân tích / tối ưu tiktok shop, gmv max, tăng doanh số
  tiktok, không ra đơn, ctr tiktok. The five priorities and where each lands:
  1. **Phần mềm AI phân tích và vận hành TikTok Shop** (commercial) → `/san-pham` title and meta.
     Home title and H1 stay as the owner set them (D46, f7337452).
  2. **Cách tăng GMV TikTok Shop** (informational; `gmv là gì` is the biggest term) → a home FAQ
     "GMV là gì, tăng GMV TikTok Shop bằng cách nào?" (in FAQPage schema) and
     `/san-pham/phan-tich-shop` title / meta / one H2 worded around tăng GMV.
  3. **TikTok Shop không ra đơn: tìm nguyên nhân qua CTR, CTOR, AOV** → `/san-pham/phan-tich-shop`
     H2 or FAQ "Vì sao shop TikTok không ra đơn?".
  4. **Tối ưu sản phẩm TikTok Shop** → `/san-pham/de-xuat-va-thuc-thi` title / meta / H2, naming
     only what Juli actually writes (title, description) per SPEC; no claim it edits images.
  5. **ROI và ngân sách GMV Max** → **no page copy**: Juli does not run ads, and an AI tool must
     not read it as an ads manager. Blog-only, later (DEBT).
  ISV truth rules (D42, D46) hold: TMĐT-first positioning, "hiện kết nối TikTok Shop, Shopee đang
  tích hợp", no Lazada / Tiki, no invented numbers, no "—" in visible copy. Also fixes the `/terms`
  meta description, which still said "kết nối TikTok Shop và Shopee" (terms 2.1 says Shopee is in
  progress). Blog drafts stay drafts (owner approves posts). Implemented in P39.
- **D48 additions** (owner, 2026-10-16, after the Semrush Site Audit of app-juli.com, crawl
  2026-10-16 12:50, 18 pages, Site Health 91 %, ships in the same deploy as P39):
  1. **AI tiêu đề / mô tả section** on `/san-pham/de-xuat-va-thuc-thi` (competitor research:
     Sapo help ranks #3 for "viết mô tả sản phẩm shopee bằng AI"; FastMoss has an AI title tool):
     Juli drafts the title and description, writes them only after the seller approves, measures at
     day 7 / 14. No claim beyond SPEC.
  2. **Structured data error** (4 pages): `SoftwareApplication` on `/san-pham` and the three
     capability pages fails Google's required `aggregateRating` or `review`. Juli has no real
     reviews (D43.3), so ratings are **never** invented: switch the type (e.g. `Service` with
     provider + offers on `/san-pham`, capability pages reference it by `@id`), keep Organization,
     WebSite, BreadcrumbList, FAQPage.
  3. **Broken internal links / 4XX** (13 links, 1 URL): Cloudflare Email Address Obfuscation
     rewrites every `mailto:` into `/cdn-cgi/l/email-protection` (404 without JS). Fix is a
     Cloudflare setting for app-juli.com (owner action, not code).
  4. **`/llms.txt`** (notice, 404 today): add a short Vietnamese llms.txt listing the public pages.
  5. Not fixed, with reason: low text-HTML ratio (Next.js payload, not thin copy); low word count
     on `/blog` (grows as posts are published), `/contact`, `/dang-ky` (task pages); `/privacy`
     long paragraphs (legal text must stay in sync with the md and contract, juli legal sync).
  6. **Three new blog posts, in Vietnamese** (no English body text; TikTok's own Vietnamese metric
     labels such as CTR, CTOR, AOV stay as TikTok writes them), status `draft` until the owner
     approves: "GMV là gì" (Semrush VN 4,400/month, KD 21), "TikTok Shop không ra đơn", "Doanh thu
     TikTok Shop giảm: checklist". Branch `fasttrack/p39b-blog` (P39-B).
  7. **Inline images in blog posts** (owner, 2026-10-16: "Thêm hình"), starting with the three
     P39-B drafts. The body renderer gains a figure block (responsive avif/webp, width/height,
     Vietnamese alt and caption, lazy-loaded, never the LCP). Images are either real Juli
     screenshots on the sample shop captioned "Dữ liệu mẫu" (reuse `public/media/cap-*`) or
     diagrams built as HTML/SVG like the covers (GMV funnel, five traffic sources, checklists);
     any number in a diagram is labelled "Ví dụ giả định". No stock photos, no TikTok or Shopee
     screenshots or logos. P39-C, branch `fasttrack/p39c-blog-images`.
  8. **More images** (owner, 2026-10-16) in `tiktok-shop-khong-ra-don` and
     `doanh-thu-tiktok-shop-giam`: three more figures each, in the H2 sections that have none yet,
     same rules as item 7. P39-D, branch `fasttrack/p39d-more-figures`.

- **D49** — Search-led tools content and a free GMV calculator (owner, 2026-10-16). Backlinks:
  owner checked, no problem, no disavow.
  1. **GMV calculator** at `/cong-cu/tinh-gmv` (P43): runs in the browser, no sign-in, no data
     leaves the page, no tracking beyond the site's existing consent rules. Inputs Lượt hiển thị,
     CTR, CTOR, AOV (or Lượt nhấp / Đơn hàng), shows GMV, the weakest step and what +X % on each
     step does to GMV; numbers are the user's own, nothing invented. Links to the "GMV là gì"
     post and `/san-pham/phan-tich-shop`; indexable, in the sitemap and llms.txt; WebApplication
     schema is **not** used (needs ratings); `WebPage` + FAQ only.
  2. **Listicle posts that name competitors** (P44), drafts until the owner approves:
     a. "Phần mềm quản lý bán hàng đa kênh 2026" (KiotViet, Sapo, Nhanh.vn, BigSeller, Haravan,
        Pancake): **Juli not listed**, it is not in this category.
     b. "Công cụ phân tích TikTok Shop 2026" (La bàn dữ liệu, FastMoss, Kalodata and others found in
        research): Juli listed once, disclosed as our product, in its own-shop analysis niche.
     c. "Công cụ AI tạo ảnh, video sản phẩm cho nhà bán TikTok Shop" (e.g. Higgsfield, CapCut,
        Canva and others found in research): **no Juli mention** beyond the site byline.
     Rules: every vendor fact from the vendor's own public pages, dated "kiểm tra ngày …"; prices
     only where the vendor publishes them; no "tốt nhất" ranking without stated criteria; no
     rating/review schema, no invented scores, no negative claims we cannot source, names used
     only to identify the product (no logos or screenshots of their UI). The existing pillar post
     "Top công cụ cho nhà bán TikTok Shop 2026" becomes the hub that links to a–c, so the posts do
     not compete for the same query.

- **D50** — Brand identities and the keyword map (owner, 2026-10-17, after Semrush blog
  research on keyword strategy and brand / AI search). `fasttrack/keyword-map.md` is the source
  of truth: one fixed brand descriptor, six identities (stable, each carried by search words
  and proven by a page), one main keyword per URL, KD ≤ 30 ceiling while the domain is new,
  quarterly review (next 2027-01). Owner approved publishing batch 1:
  `gmv-la-gi-tiktok-shop` and `chi-so-tiktok-shop-ctr-ctor-aov` (2026-10-17). Research found
  llms.txt is unconfirmed by AI providers (kept, low priority) and no special schema is needed
  for AI Overviews; Organization `sameAs` and third-party mentions matter more.

- **D51** — Gate A for the usable simulation models (grill Q1–Q6, product owner, 2026-10-17).
  Context: juli-sim-pilot adopted a 16-step ML pipeline (owner, 2026-10-17); PIPELINE.md /
  CONTRACT.md exist only for v0.3 and the funnel simulator (with D36 as its click step); every
  existing number is validation; frozen once-only test sets are registered in
  `ml_pipeline/frozen_test.json` (`ml_guard.py`).
  1. **v0.3 Step 14 metric (Q1 A):** both ELPD (> best baseline by 2 SE → model usable as priors)
     and the D40.8 lever rule per lever (same sign, 90 % interval excludes 0), plus within-niche
     rank correlation of real sales as a plain companion.
  2. **FastMoss temporal test (Q2 A):** fit on the 2026-10-13 snapshot only, freeze, predict the
     snapshot-2 7-day sales from snapshot-2 inputs; score products in both snapshots and new
     products separately. Before the test the owner wants v0.3 and the funnel **re-run** on current
     data with the audit's fixes (in-fold selection, shop-group splits, figures, Gate B rationale),
     frozen at Gate C before snapshot 2 is opened.
  3. **client shop A test after 2026-10-08 (Q3 A):** products treated in a D34 group are excluded from
     their start date; only controls and untouched products are scored.
  4. **Funnel Step 14 metrics (Q4 A):** on new client shop A days — CTR Spearman and MAE vs the category
     median, quantity log-likelihood (1 / 2 / 3+); on D34 wave 1 — share of real effects inside the
     frozen 90 % interval, sign agreement, mean z.
  5. **D34 results are test first, training after (Q5 A):** each wave scores the frozen simulator
     once; only then may `reweight.py` / `meta.py` / `sim_calib.py` learn from it (delays the D45.5
     new-pack offset); later waves are new registered test sets.
  6. **Pre-registered predictions (Q6 A):** for each D34 group, one simulator run before the group
     ends is recorded (run id, commit, PRIORS_VERSION, predictions with 90 % intervals); only that
     prediction is scored; recording it is that wave's Gate C.

- **D52** — Ops shows an empirical-Bayes shrunk group lift next to the raw lift (owner,
  2026-10-17; fast track P45). Winner's-curse guard after Azevedo et al. 2019 ("Empirical Bayes
  Estimation of Treatment Effects with Many A/B Tests"): a group picked because its lift looks
  big is, on average, luckier than it is good.
  1. **What.** For each D34 group comparison (primary metric, the Ops-rule reading, all-channel
     AOV / items per order, card CTR): observed log-lift `y` and its SE, shrunk
     `w·y + (1 − w)·μ` with `w = τ² / (τ² + se²)`, plus a 90 % interval; stored in the verdict JSON
     next to the raw numbers (`primary.eb`).
  2. **Prior per lever type** (lever × metric × channel). With ≥ `group_eb_min_groups` (3) draws
     from measured groups of that lever across all shops (several groups of one shop are
     combined within the shop first, inverse-variance; the group being shrunk is left out):
     μ and τ by DerSimonian–Laird. Otherwise the default N(0, `group_eb_prior_sd`² = 0.15²) on the
     log-lift. Both tunable per shop in DiagTunables.
  3. **Cross-tenant read only in Ops**, through a SECURITY DEFINER function executable by
     `juli_ops` only; it returns verdict comparisons (no product rows), and only aggregate numbers
     (μ, τ, n draws) leave the backend. The stored verdict (written by the seller-scoped pipeline)
     always uses the default prior; the Ops groups page re-shrinks with the pooled prior when one
     exists and says which prior it used.
  4. **No change** to the verdict label, strength, the seller sentence ("Kết quả nhóm") or any
     seller route (D45 scope rule).

- **D53** — Gate A amendment for the simulation models: causal scope, data roles, metrics,
  objective (owner, 2026-10-17; amends D51).
  1. **Estimand:** the effect of a content change (title, description, images, price
     presentation, pack options) on per-impression rates (stop, CTR, CTOR, items per order,
     GMV per impression), holding social proof (sold, review count, stars) and exposure (rank,
     position) fixed. Causal loop recorded: sales → reviews → rank → impressions → sales, and
     sold / stars shown on the card → CTR. Cross-section content coefficients are biased by
     selection on rank (only search pages 1–3 were collected — a collider) and are weak priors only;
     content-effect evidence comes from within-product D34 tests.
  2. **Scope:** card-level simulation applies to products that are seen (tier A: enough card
     impressions to read a test within 4 weeks, or pages 1–2 for the main keyword; TikTok judged
     by real impressions per channel since most traffic is feed). Tier B (low visibility) gets
     visibility recommendations (keywords / title SEO, video / LIVE / affiliate traffic), tier C
     (almost no impressions) is monitored only. Thresholds are set from data at steps 9–12.
  3. **Data roles:** (1) ideas — de-identified review text and competitors' sales generate
     proposals; (2) priority — own sales / impressions set tier and expected GMV for test selection;
     (3) fixed context — pre-period sold / reviews as CUPED covariates and as the standardised
     context in the simulator; (4) outcome — new sales / reviews after a change. Rank is never a
     feature (tiering only). **Review text** may be a feature as a product-quality control, only
     from reviews dated before the prediction time and as shares (not counts). Hypotheses to test
     on current data: H1 — within a niche, rank is explained by review count and stars and review
     text adds nothing; H2 — time-cut review text predicts CTOR / sales beyond count and stars.
     NLP: PhoBERT run locally (owner, 2026-10-17).
  4. **Metrics:** no R² target. Use D51 metrics plus rank correlation ≥ 0.3 between predicted and
     real D34 effects (G13), 90 % interval coverage, and R² relative to the split-half noise
     ceiling for reporting only.
  5. **Objective:** for each segment, the simulator compares the original A with the change A* on
     the same page (same competitors B, C…, same position, same random numbers, plus "scroll
     past"); Score = Σ_segments share × E_page[P(click) × CTOR × AOV] = expected GMV per
     impression, compared with a 90 % interval; results reported per segment. A per-segment
     guardrail (warn when A* clearly lowers a large segment) is decided **after looking at the
     data** (segment shares and simulator noise), proposed at Gate B. "A/A" keeps its meaning (two
     identical arms); "A vs A*" is a real test. The real D34 test measures the product's absolute
     metrics, not where clicks came from.

- **D54** — Gate B approved for v0.3 and the funnel simulator (owner, 2026-10-17). Approved as in
  each `ml_pipeline/GATE_B.md`: (1) v0.3 preprocessing `train` (training-fold medians) inside CV
  and `snapshot` for the temporal test; (2) funnel selection `infold` (y_rel centring, default
  levers, empirical-Bayes priors computed on training folds only); (3) step-10 candidates —
  hierarchical CTOR pooling, KG with feasibility / cost, rank-independent content score, exposure
  tiers A/B/C, KG on absolute expected GMV; (4) segment guardrail: a segment is large at ≥ 25 % of
  the product's simulated GMV, a drop is clear when the 90 % interval is below 0 and the median
  drop ≥ 5 %, warn only; (5) review text stays out of the main specs (H1/H2 found no added value
  on current data) and is kept for idea generation and a retry with more reviews. Next: steps
  9–12 on validation folds only, then Gate C before FastMoss snapshot 2 is opened.

- **D55** — Overnight $0 research findings adopted (owner, 2026-10-17: "đồng ý tất cả"; list in
  `~/juli-sim-pilot/research/overnight_findings_proposals.md`, items 1–12).
  1. **Ops (fast-track phase):** TikTok GMV includes cancelled and refunded orders (Seller University
     definition) — group-verdict AOV / revenue use net-of-cancel/refund values where the data has
     them, else the label says so; the Ops / chi-số guides state that TikTok's "conversion rate"
     (unique buyers / unique page views) is not Juli's CTOR, and that the product-card channel is the
     remainder after LIVE and video. Ops-only; the seller-facing sentence is unchanged unless a
     separate decision says otherwise.
  2. **Simulator / v0.3 (step 7–8 changes, a new candidate configuration PRIORS_VERSION
     2026-10-17c evaluated on validation next to the D54 configuration before Gate C; Rerun log
     entries required; nothing fitted on frozen data):** exposure tiers by channel; SPS and the share
     of 1–2★ reviews as context variables (not levers) with H1 re-tested as a threshold effect;
     FastMoss creator / video counts tagged leakage-risk; price-banner prior narrowed to a small causal
     effect (log 0.02–0.20); pack options kept conservative (mix shift, not new demand; offset −1 kept);
     free-ship and social-proof priors confirmed as they are; stop-step priors replaced by the
     intent × position ranges of `stop_step_evidence.md`; spend-archetype shares narrowed around
     Cimigo 2025 leaving room for 45+.

  **D55.1 implementation note (P47, 2026-10-17, branch `fasttrack/gmv-net`).** Data check: the
  daily product analytics rows every group verdict reads (`analytics_performance_intervals`:
  `gmv`, `sku_orders`, `items_sold`) carry no cancel / refund field (the mapper drops A-34
  `total_performance.refunds` and A-33 `cancel_and_refunds`), but the shop's own orders are
  polled each cycle: `silver.orders` (`status`, `tiktok_created_at`), `order_items` (product,
  quantity, `line_total`) and `silver.returns` (`refund_amount`, `status`). So net values are
  derivable: `services/action_cards/group_net.py` turns them into per product-day shares of
  orders / units / value cancelled or refunded (order day in shop time; a refund counts against
  its order's day; partial refunds remove only their amount) and scales the analytics day by
  them (shares, not order sums, because `order_items` keeps one row per order × SKU). Used only
  when the shop's orders span days −42 … 13 of the group; otherwise TikTok's GMV, labelled. Net
  feeds all-channel AOV and items per order in `verdict.metrics`, an Ops group's primary, the
  false-alarm replay, the guard text and the EB lift, each with the TikTok-GMV reading under
  `gross`; a card group's primary (the seller's "Kết quả nhóm") stays on TikTok's GMV and its
  net reading is `verdict.net` (Ops only). Ops shows "… (đã trừ huỷ/hoàn)" with "… (gồm đơn
  huỷ/hoàn, theo TikTok)" beside it, and "Doanh thu (đã trừ huỷ/hoàn)" vs "GMV TikTok (gồm
  huỷ/hoàn)" for the 14 days before launch. The Ops chi-số guide §5.5 adds the three TikTok
  definition notes (GMV incl. cancel / refund; TikTok "conversion rate" ≠ CTOR; Thẻ sản phẩm is
  the remainder after LIVE and video). Seller copy and the seller guide unchanged; no migration.
  Open points in DEBT (P47).

- **D56** — Continuous SEO blog plan (grill G1–G7, owner, 2026-10-17; `grill-content-plan.md`).
  The plan and its rules are `fasttrack/content-plan.md`: competitors in three rings (direct ones
  named only in comparison posts and never linked; no chatbot / "AI chốt đơn" listicles);
  primary sources cited with title + link, competitor pages by name and date without a link;
  posts framed from seller pain points plus a TMĐT-changes track; 3–4 drafts a week in month 1,
  published gradually by the owner; length by intent (the 3,000-word floor is dropped except for
  pillar / comparison posts); weekly automated Search Console report and an 8-week review per
  post; brand signals (G7) deferred. Work: P46-A (source-link and length rules in code, weekly
  report), P46-B… (month-1 posts).

- **D57** — D34 for now: no group test; independent tests with a synthetic control (owner,
  2026-10-18; Gate C question (d), option B). Group tests wait until the shop is ready (the only
  readable tier-A picks are pack options, which the owner deferred). Meanwhile every content change a
  seller approves through a card (title, description, cover) is treated as an **independent test**:
  a prediction is registered before the change (D51.6), the product is compared with untouched
  products of the same shop / niche over the same days plus the CUPED pre-period adjustment, the
  result is labelled "Tham khảo" in Ops while its interval is wider than the drift floor, and
  results of the same lever type are pooled across products and shops by empirical Bayes (D52,
  `meta.py`). Step 14 for the simulator's lever effects therefore scores these pooled independent
  tests instead of a D34 wave, once enough exist. Gate C itself is not yet approved — the owner wants
  further optimisation before the FastMoss snapshot-2 freeze (~2026-10-20).

- **D58** — Rules for the no-new-data optimisation round before Gate C (grill P1–P6, owner,
  2026-10-18; method: identify a specific weakness from evidence → change one factor → test against
  pre-set criteria → record and decide).
  1. **Order (P1 A):** W6 cleaning-rule bias → W1 Shopee within-niche ranking (Spearman ≈ 0) → W3
     Client shop A panel CTR / CTOR losing to its baseline + over-wide intervals → W5 interval calibration of
     the other funnel steps → W2 FastMoss within-niche ≈ baseline. W4 (per-product CTOR has no
     signal) is a data limit and is skipped. Weaknesses are listed in each `ml_pipeline/WEAKNESSES.md`.
  2. **Acceptance (P2 A):** accept only if the primary metric improves by > 2 shop-clustered SE, no
     secondary metric (within-niche Spearman, MAE, 90 % coverage kept within 85–95 %) worsens by
     > 1 SE, and the role / leakage checks and tests pass; 1–2 SE → experimental (flag, off by
     default); < 1 SE or a rule violation → revert.
  3. **One factor (P3 A + owner addition):** each experiment changes exactly one factor of one kind
     (cleaning rule / feature / prior / preprocessing / model structure); ≤ 3 tries per weakness,
     chosen by inner CV and reported once on outer folds; an accepted change becomes the new baseline
     (sequential, never bundled). If a factor is not accepted, another factor may be tried for the
     same weakness (within the 3 tries), and a rejected factor may be retried once for another
     weakness if there is a reason it fixes it (logged "retry from W_x").
  4. **Validation wear (P4 A):** one of the five shop folds (hash-fixed, fingerprinted) is held out as
     a development-test fold; the round uses the other four; at the end the final configuration vs
     the D54 / 17c starting point is scored once on that fold — gains that do not hold there are
     treated as overfit and dropped. It does not replace the frozen final test sets.
  5. **Decisions (P5 A):** accept / experimental / revert, each a row in `runs.csv` and the
     "Nhật ký tối ưu" section of PIPELINE.md (weakness, factor, variant, commit, primary ± SE,
     secondaries, state, one-line reason); accepted changes are frozen only through Gate C.
  6. **Time box (P6 A):** deadline evening 2026-10-19, in the P1 order; unfinished weaknesses move to
     the next round; morning of 2026-10-20: score the development-test fold once and re-present Gate
     C; FastMoss snapshot 2 is frozen on arrival and scored only after Gate C.

- **D59** — Two tiers of blog content and a unique hero per post (owner, 2026-10-18; amends D56).
  1. **Low-level = reach** (search intent, top of funnel): `format` pain and news. **No mention of
     Juli** in body, FAQ, figures or meta; no Juli UI screenshots ("Dữ liệu mẫu" `cap-*`), no
     feature descriptions, no links to `/san-pham*`, `/ket-noi/*`, `/dang-ky` or the demo. The
     page's end-of-post CTA becomes a neutral box (free GMV calculator `/cong-cu/tinh-gmv`, related
     posts); site header and footer stay. Posts: the 13 pain posts (incl. pre-D56
     `tiktok-shop-khong-ra-don`, `doanh-thu-tiktok-shop-giam`) and the 3 news posts.
  2. **High-level = conversion**: Juli how-to / feature guides, "the specific problem Juli solves"
     posts, and TMĐT expertise pillars (`gmv-la-gi-tiktok-shop`, `chi-so-tiktok-shop-ctr-ctor-aov`,
     `toi-uu-the-san-pham-tiktok-shop`), the tools hub and the analytics-tools comparison. These
     may describe Juli and show its UI, within SPEC. New `format: "guide"` for Juli how-to posts.
     The two Juli-free comparison posts (đa kênh, AI ảnh/video) stay as they are.
  3. **Hero images**: every post gets its own hero, distinct in composition and colour, not a Juli
     UI and not a shared motif; rendered with a new still in `juli-content-engine`
     (Remotion, Be Vietnam Pro with the Vietnamese subset, site tokens), then converted into the
     landing cover variants (600 / 1200 at 16:9, OG 1200 × 630).
  Work: P48-A tiers in code + neutral CTA + tests; P48-B/C strip Juli from the reach posts;
  P48-H heroes (content engine + landing); then high-level guides (P49).
- **D59 additions** (owner, 2026-10-18):
  4. **Reach → conversion link only in the end-of-post box.** Reach post bodies never link to a
     Juli page or a Juli guide. Once the matching guide exists, the neutral end-of-post box gets
     one secondary line "Đọc hướng dẫn liên quan" to that guide, with no "Juli" in its text; each
     reach post maps to one guide (P49).
  5. **Conversion posts (P49)**, eight: guides `huong-dan-ket-noi-tiktok-shop-voi-juli`,
     `doc-phan-tich-tiktok-shop-theo-luong-truy-cap`, `duyet-de-xuat-toi-uu-san-pham-tiktok-shop`,
     `do-ket-qua-ngay-7-ngay-14-hoan-tac`, `dung-thu-juli-ai-mien-phi-3-thang`; problem posts
     `tim-san-pham-keo-gmv-xuong-tiktok-shop`, `ctr-the-san-pham-thap-doi-tieu-de-anh-bia`,
     `ctor-thap-viet-lai-mo-ta-san-pham`. Facts follow the newest decisions where SPEC lags
     (quick scan 14 days / reading 60 days / history to 180 days, card limits per D24.17 and
     D25.12); cover photos only with the seller's photo (D13); nothing about control groups
     (D34), simulation (D35/D45) or the AOV lever, which are not live; competitor-price reasons
     only as optional (D22). Before writing, fresh sample-shop screenshots replace the outdated
     `cap-kn-dang-nhap`, `cap-kn-quet-nhanh`, `cap-pt-nghen`, `cap-dx-the`, `cap-dl-ngay-7`,
     `cap-pt-lich-sale`, and add a cover-photo card, a CTR card, a day-14 final label and the
     current sign-in screen (P49-S).

- **D59** — Gate C approved for v0.3 and the funnel simulator (owner, 2026-10-18), after the D58
  no-new-data round (no factor accepted; dev-test fold confirmed the starting configuration).
  Frozen: v0.3 config c (no `log_creators`), preprocessing `train` in CV / `snapshot` for the
  temporal test, panel primary = category-rate baseline, panel priors pinned to run
  `20261013-134400-v02`, `price_gift` dropped, D58.1 definitions (median point metrics,
  expected-sign lever rule, pre-registered persistence baseline); funnel PRIORS_VERSION 2026-10-17c,
  inner-fold calibrated CTR interval, selection `infold`, CTOR pooling recorded only, quantity
  report-only, D34 replaced by independent tests (D57). Step 14 runs once per frozen set through
  `ml_guard.final_test`: FastMoss snapshot 2 (~2026-10-20), client shop B new-shop set, client shop A after
  2026-10-08, pooled independent tests when enough exist. Metric.vn and FastMoss snapshot 2 feed
  the next optimisation round only after Step 14.

- **D60** — Five product and sample-data fixes (owner, 2026-10-18, "Sửa 5 lỗi sản phẩm và dữ liệu
  mẫu"; found by the P49 writers).
  1. **Sample shop data**: the day-7 / day-14 sample shows a title change on a CTOR target — make
     the lever match the target (title → CTR on Thẻ sản phẩm, description → CTOR measured on all
     channels, D22 / D32); the "Kéo xuống" product rows plus "Còn lại" must add up exactly to the
     tile and the "Tổng" row. Recapture the affected screenshots.
  2. **`/san-pham/de-xuat-va-thuc-thi`**: remove the "mua nhiều giảm nhiều" AOV lever (Ops-only,
     D45); the hero lead must say Juli replaces the cover only with the seller's photo, after
     confirmation (D13).
  3. **`/san-pham/do-luong-gmv`**: remove the "Nhóm đối chứng (đang thử nghiệm)" section and any
     control-group claim; D34 groups are not shipped to sellers.
  4. **Retention approved**: D43 additions 3 (a sign-up that does not become a customer is kept at
     most 12 months, then deleted; deletion on request within 30 days) is confirmed; `/privacy`
     already says so. DEBT: build the purge job before 10/2027.
  5. **Price wording**: one plan, written "500.000đ/tháng" everywhere (home, `/san-pham`, FAQs,
     meta, JSON-LD offer text, llms.txt, blog), matching `/terms` §5; no "từ".
  Work: P51-A (demo sample data + recapture), P51-B (landing pages, items 2, 3, 5).

- **D61** — Public content does not expose Juli's algorithms or models (owner, 2026-10-18: "chúng
  ta không lộ chi tiết thuật toán và mô hình của Juli", then "sửa hết các lỗi lộ thuật toán").
  Audit of 2026-10-18 (103 leaks, 35 borderline). On every public surface (landing pages, blog,
  FAQs and their JSON-LD, figure alts and captions, llms.txt, demo screens and the seller-facing
  card copy from the backend) remove or generalise: the recoverable / expected GMV formulas Juli
  uses; numeric thresholds, data floors and verdict multiples; card caps, slots and validity
  windows beyond "Juli đề xuất mỗi ngày một số thẻ"; priority, demotion, cooldown and learning
  coefficients; trigger and ranking logic; the rules-vs-AI architecture; control groups and
  simulation; peer medians; model names and versions. Keep: TikTok's public metric definitions and
  GMV identity; the workflow (analyse → propose → approve → write title / description, cover only
  with the seller's photo → measure day 7 / day 14 → undo); the 14-day baseline the seller sees;
  data read / written and security commitments; naming the AI provider where data is sent
  (`/ket-noi`, `/privacy`); result labels shown in the product. Reach posts keep do-it-yourself
  advice but without Juli's exact rules (no 2×, 30-order or one-third holdback rules). Legal text
  (`/terms`, `/privacy`) is owned by the legal/PDPL work and is acceptable as is. A test blocks the
  known leak patterns from returning. Work: P52-A (product pages, home, calculator, SEO),
  P52-B (guides), P52-C (reach posts, pillars, tools posts), P51-A extended (demo + backend card
  copy, recapture).

- **D62** — Repo cleanup from the 2026-10-18 audit (owner, 2026-10-18; audit in
  `~/juli-audit/SUMMARY.md`, `backend.md`, `repo_hygiene.md`). Approved: **A1–A4** (real faults:
  register the P23 `product_history` tasks on a fresh worker, which turns the nightly
  product-history fan-out on in production for the first time; route the 8 new deep imports
  through package roots and re-derive the boundary baseline; make repo-state-pinned tests read
  the tree; declare the check job's database disposable in `fasttrack-deploy.yml`), **B**
  (safe cleanup: worktrees/branches already merged, the `etl/topics.py` shim, generated
  artefacts, LEGACY markers without behaviour change, archiving LOG / DECISIONS / DEBT before
  2026-10-12), **C1** (remove `apps/dashboard`, with its `pr.yml` job, build script and the
  tests that guard it) and **C2** (remove the three unlinked demo routes
  `/decisions/in-progress/*`, `/decisions/recommendations/*`, `/settings/workflows/*`, fixing
  the `demo-shell` regex and tests). Each C item lands as its own change with its evidence. Not
  approved here: A5, C3–C8, D (branch reunification), and anything on the frozen ML path or in
  auth / RLS / migrations / legal. Work: phase P53 — P53-A (A1–A4, B3, B4, B6, B7, branch
  `fasttrack/cleanup-a`), P53-C2 (branch `fasttrack/rm-legacy-routes`), C1 on its own branch.

- **D63** — Apply the open Dependabot pip bumps on the fast-track branch (owner, 2026-10-18,
  approved fast-track phase "apply the open Dependabot pip bumps properly"). The ten open
  Dependabot pip PRs target the frozen `main` (D2, D3), so they are applied here as one set instead
  of merged there. Applied (one `backend/constraints.txt` regeneration with
  `pip-compile --upgrade-package`, no other pin moves): pyjwt 2.13.0 → 2.15.1 (security: 2.14.0
  GHSA fixes for HMAC key confusion, JWKS redirects/refresh, malformed JWS; 2.15.0 recursion →
  `DecodeError`), starlette 1.6.0 → 1.7.0 (FastAPI 0.141.1 needs only `starlette>=0.46.0`),
  markupsafe 3.0.4, python-dotenv 1.2.4, tzdata 2026.5, amqp 5.4.1 (kombu 5.6.2 allows
  `<6`), wcwidth 0.9.2, and mypy's ast-serialize 0.12.1 / librt 0.16.0. Also pinned
  cloudpickle 3.1.2 (joblib dependency the old lock had missed; the same version was already
  installed unpinned). Deferred: pydantic-core 2.49.0 — only pydantic 2.14.0b2 (a beta) pins it;
  stable pydantic 2.14.x pins 2.50.x, and a pydantic minor is its own phase. Floors: pyjwt
  `>=2.15.1` and python-dotenv `>=1.2.4` in `backend/pyproject.toml` and root
  `requirements.txt`; the five floors Dependabot had raised only in `requirements.txt`
  (uvicorn, sqlalchemy, psycopg2-binary, alembic, xgboost) raised in `pyproject.toml` to match,
  so the two files are identical again. No code change. The Dependabot PRs are closed by the
  owner after merge; `.github/dependabot.yml` is read from `main`, so its fix waits for the
  merge back. Work: P54.
- **D64** — Deploy gates: the fast-track deploy runs the full no-database unit suite, the
  frontend checks and mypy + bandit before it deploys (owner, 2026-10-19, approved
  fast-track phase; follows the 2026-10-18 decision recorded with D62 to add them once the
  suite is green). Each of the three new jobs needs only `validate`, so it runs beside
  backup → check. `deploy` needs `[check, build, frontend, backend-unit, static]`. The job ids
  are stable and listed in `fasttrack/README.md`.
  1. `frontend`: `pnpm install --frozen-lockfile` on Node from the new root `.nvmrc` (20).
     Runs demo and landing `eslint`, `tsc --noEmit` and `vitest` (what `check:demo` /
     `check:landing` run, minus `next build`, which `build` already does), plus
     `packages/ui` and `utils` tests. `packages/theme` is left out until its 2 stale tests
     are settled (DEBT P55).
  2. `backend-unit`: `pytest tests/unit -m "not live"` with no `DATABASE_URL` and full
     history. Postgres tests skip through `requires_postgres`. The tests that failed only
     for lack of a database were fixed (the seam they needed is a factory, not a database),
     or marked `requires_postgres` where they genuinely open one. A per-test timeout is
     raised only where it is needed, by marker.
  3. `static`: `mypy --config-file backend/pyproject.toml backend/src/juli_backend` and
     `bandit -r backend/src/juli_backend -ll`, on the whole package (about 1 min and 15 s).
  4. **Option A (owner) for the #1682 prior-figure check: fix the root, never loosen it.**
     The test-quality detector now follows imports into `conftest.py` and `tests/` packages
     and judges helpers by their bodies. It credits asserting methods of same-file classes
     and third-party `assert_*` / `expect_*` callables. It never credits production code
     named `assert_*`. The prior-figure claim is evaluated over a recorded fixed set:
     `eval/quality_prior_figure_set.json` holds the layer's helper-credited members at the
     branch point 0739f4da. `reconcile --write` only prunes it. The tolerance stays at 15.
  Work: P55.

- **D68** — Legal terms and data rules after the PDPL grill (owner, 2026-10-18). Research: Viettel AI
  and FPT (FPT Shop, FPT IS) privacy texts, Luật 91/2025/QH15, Nghị định 356/2025/NĐ-CP, Luật Trí tuệ
  nhân tạo 134/2025, Luật BVQLNTD 19/2023 Điều 25, BLDS 2015 Điều 405.
  1. **Customer is B2B only**: businesses, household businesses and sellers using Juli for commercial
     purposes; /terms says they are not consumers (keeps Juli outside Luật BVQLNTD Điều 25).
  2. **Improving Juli's models is a condition of use**, on de-identified data only: business data and
     seller data are de-identified before any analysis/training pipeline; identifiable personal data is
     never used for training; buyer data is never used for training and is anonymised before entering
     any pipeline. Google user data stays excluded (Limited Use). Replaces the P42 opt-out
     ("yêu cầu ngừng sử dụng… bất kỳ lúc nào") and the "chỉ ở dạng cấu trúc" limit.
  3. **Ownership**: customer data belongs to the seller; Juli holds a perpetual, irrevocable licence to
     de-identified data; models, weights and aggregates are Juli's; on deletion raw data is deleted and
     models are not retrained.
  4. **Liability: total exemption** ("không chịu trách nhiệm bồi thường dưới bất kỳ hình thức nào… dù
     trực tiếp hay gián tiếp"), enumerated losses, "kể cả khi đã được thông báo", a **separately
     accepted** clause, plus severability. Owner accepted the BLDS Điều 405.3 risk (a court may void a
     standard-form exemption); counsel to confirm.
  5. **Juli terminates only for listed breaches**; may change or retire single features with notice;
     whole-service discontinuation keeps 30 days' notice.
  6. **Rights**: in-app Cài đặt → Quyền riêng tư plus e-mail; reply within 2 working days; withdraw /
     restrict / object done within 15 days; access / correct / export 10 days; delete 20 days (NĐ 356
     Điều 5). Opt-outs: marketing, ad measurement, shop-as-case-study (opt-in).
  7. Cross-border: disclosure only; no server locations on the page.
  8. **Changes**: 15 days' notice by e-mail and in-app; continued use = acceptance. The D68 text itself
     takes effect **immediately** (owner), shown with an in-app re-acceptance strip.
  9. Disputes: negotiate 30 days, then the court where Juli is headquartered; Vietnamese law.
  10. **Retention**: after a seller stops using Juli (account deletion requested), 30 days to export,
      then deletion; invoices 10 years.
  11. Citations: Luật 91/2025/QH15 + Nghị định 356/2025/NĐ-CP (NĐ 13/2023 replaced 01/01/2026).
  12. Paid fees are never refunded.
  13. Pages show the date only, no version number.
  14. Scope: **website only** (/terms VI, /privacy VI + EN); the md v2 sources and the client shop B contract are
      not touched (DEBT); the contract still prevails for the pilot shop.
  15. E-mail notices use the existing SMTP mailer (`services/ops/mailer.py`); Resend, the owner's
      pick when told no mailer existed, is deferred (DEBT).

- **D65** — The first fast-track `backend-unit` run (39214813315, tag
  `fasttrack-deploy-20261019T0715Z`, 310cc0e1) failed two tests that passed locally. Both were
  environment differences, not the 2026-10-19 branch cleanup and not product bugs. Fix the
  checks so they mean the same thing in CI and locally; never skip them (agent, 2026-10-19,
  within the approved fast-track CI scope; owner merges).
  1. **Gate sweep context.** `eval.gate_scoring.run_gate` passed the runner's
     `GITHUB_EVENT_NAME=push` / `GITHUB_REF_NAME=<tag>` to the gates, and
     `check_phase_run_correlation` correctly fails closed on that unsupported flow. Locally none
     are set, so the gate saw the issue tier. `gate_env()` now removes `GITHUB_EVENT_NAME`,
     `GITHUB_REF_NAME`, `GITHUB_HEAD_REF` and `GITHUB_BASE_REF` and pins
     `GITHUB_HEAD_REF=feat/issue-<n>-gate-scoring` and `ISSUE_NUMBER`. Every sweep therefore runs
     in the issue tier with the full required set, in any workflow, on any tag or branch. The gate
     itself is unchanged. It still fails closed on a tag push, and the regression test asserts
     that it does.
  2. **Dissolved evidence.** Two negative-dataset rows cite the PR #1472 commits `d408041c` and
     `62a70cec`. The squash-merge on 2026-09-01 dissolved them, and the head branch was deleted
     at merge. No branch or tag reaches them, so no clone gets them at any depth, and in a
     complete clone the resolver reported MISMATCH. The local repo is shallow (since 2026-10-18
     21:42), so there the rows were MISSING_SOURCE and passed. GitHub still holds both under
     `refs/pull/1472/head`. They are declared in `eval.negative_dataset.ARCHIVED_COMMIT_REFS`,
     and an absent declared commit is MISSING_SOURCE at any depth. The `backend-unit` job
     fetches `archive_fetch_refspecs()` into `refs/archive/*` and sets
     `JULI_REQUIRE_ARCHIVED_COMMITS=1`, so in the deploy gate the rows must RESOLVE with their
     digest checked. An undeclared commit missing from a complete clone stays MISMATCH. The
     declaration must equal `DISSOLVED_COMMIT_ROWS`. No ref needs restoring or pushing.
  Work: P56.

- **D67** — Two production bugs from the 2026-10-19 VPS worker log (release `efb1df92`),
  fixed on `fasttrack/prod-bugs` (owner, 2026-10-19: investigate in code, fix on a branch, no
  SSH / live DB / TikTok calls). Numbered P58 / D67 because `fasttrack/ci-fix` and
  `fasttrack/rollback-fix` both claim P56 / D65 in flight; P57 / D66 is left for whichever of
  them renumbers.
  1. **TikTok epochs are read defensively everywhere `epoch_to_naive_utc` is used.** The
     202309 OAS says seconds; production Search Activities rows carry milliseconds (already
     noted for coupons in `services/shop_diagnosis/promotions.py`). Seconds, ms, µs and ns
     are told apart by magnitude (≥ 10¹¹ is ms: 10¹¹ s would be the year 5138). `0`, `None`,
     `""`, bools and junk are `None`. The function never raises.
  2. **One bad promotion never loses the shop's sweep.** Each activity's upsert (listed,
     detail, change row) runs in a SAVEPOINT. A failure is logged as
     `product_history_promotion_skipped` with `activity_id` and `stage`, and the id lands in
     `PromotionsResult.skipped`.
  3. **A read credential with no `shop_cipher` is repaired at the run's entry, once.**
     `_scoped_shop_run` (bootstrap, history, cycle) calls `backfill_shop_cipher`: Get
     Authorized Shops (needs no cipher), the same binding invariants as the OAuth write
     (#1200), then the cipher is stored. A definitive miss marks the credential
     `needs_reauth` with an explanatory `last_refresh_error`. Definitive means zero or several
     shops, a shop with no cipher, or a binding conflict. The pollable-shop enumeration
     already excludes `needs_reauth`, so the 15-minute bootstrap retry stops, and the seller's
     reconnect clears it (OAuth stores a verified cipher and sets `active`). A transient
     failure (network, 5xx) changes nothing and retries on the next tick.
  4. **Logged TikTok URLs keep the path and lose the query.** `TikTokClient` re-raises HTTP
     and transport errors with `?<query redacted>` in place of the signed query (`app_key`,
     `timestamp`, `sign`, `shop_cipher`; `access_token` on legacy `/api/` routes). The type
     is kept so retry classification is unchanged. The vendor error body is still appended.
     The errors are raised `from None`, so the unredacted original is not chained into a
     logged traceback.
  Work: P58.

- **D66** — Rollback works again for the fast-track layout (owner, 2026-10-19, approved
  fast-track phase; the owner verified on the VPS the same day that `juli-web` is disabled +
  inactive, nothing answers on 127.0.0.1:3000, and the Celery worker registers every
  `product_history` task).
  1. **juli-web is gone from everything that runs.** `infra/systemd/juli-web.service` and
     `infra/scripts/env/web.env.example` are deleted; `fetch-secrets.sh` and
     `refresh-secrets.sh` no longer read `juli/web/production` or write
     `/etc/juli/web.env`; the IAM policy template drops its ARN. A test fails if any script,
     unit, nginx conf or workflow line (comments aside) names `juli-web`, `web.env`,
     `juli/web/production` or `127.0.0.1:3000`. The AWS secret is deleted by the owner, only
     after this is deployed (the old `fetch-secrets.sh` exits 1 without it, and it is
     `ExecStartPre` of juli-api and both Celery units).
  2. **One rollback = one earlier deploy, all lanes.** `rollback-release.sh` restores the
     state right after deploy #k of `deploy-history.log`: per lane, the newest release <= k
     carrying that lane's artifact (`.venv/bin/uvicorn`, `apps/demo/...next`,
     `apps/landing/...next`), because a deploy only builds changed lanes. A pruned release on
     the way down fails the plan; nothing is guessed. Default target: the deploy before the
     live one ("live" = the last deploy line, or the deploy a later `ROLLBACK-TO` line
     returned to), skipping releases a rollback moved back away from (a forward move or a
     redeploy clears that mark). Forward is the same operation with a newer SHA.
  3. **The deploy's own cutover, no rebuild.** API and Landing: target on the free slot ->
     loopback checks (API `/health` + response shape; Landing HTML + real CSS/JS via
     `verify-release-assets.sh`) -> nginx include switch + reload -> `<lane>-runtime.env` and
     the TARGET release's unit -> symlink -> public check, with an automatic undo to the
     previous slot if it fails. Demo: `rollback-demo-release.sh` (#839), then the public
     check. API also installs the target's Celery units, restarts worker + beat and checks
     the worker's queues. Order: back = landing -> demo -> api, forward = api -> demo ->
     landing. The first failing lane stops the run; the PASS/FAIL summary names what moved.
     The script sources `deploy.sh` (DEPLOY_SOURCE_ONLY=1) for the lane table and switch.
  4. **The database is never touched.** No migration, downgrade or restore. `--plan` warns
     when the live code has migrations the target lacks. Restoring the verified pre-deploy
     dump is a separate owner decision (runbook §5).
  5. **`rollback.yml` is the fast-track path.** Triggers: a `fasttrack-rollback-*` tag on the
     branch (`-plan-` prints only; `-to-<sha|fasttrack-deploy tag>` picks the target) or
     `workflow_dispatch` with ref `fasttrack/optimize-product` (`action` plan | rollback |
     verify, default plan). It never fetches or checks out anything in `~/Juli-AI-v2`
     (rollback runs the script the last deploy left there, gated on
     `ROLLBACK_INTERFACE=2`), shares `release-refs/heads/main` with the deploy, and ends with
     a public check from the runner. No new workflow file: `rollback.yml` already exists on
     `main`, so it can be dispatched.
  6. `deploy.sh`'s `celery_unit_queues` skips comment lines. It read an old `-Q` list quoted
     in `juli-celery-worker.service`'s comments, so `ingest_priority`, `ingest_backfill` and
     `content_analysis` were never verified after a deploy (found by the simulation). Deploys
     now check all six.
  Proven locally by `tests/unit/test_rollback_release_simulation.py` (the real scripts
  against stubbed systemctl / systemd-run / journalctl / nginx / curl). The live drill is
  the owner's (runbook §6). Work: P57.

- **D69** — Search Inventory's 12019008 no longer wedges a shop's sync (owner, 2026-10-19,
  approved fast-track fix of the production log of 11:52 UTC, release `98b36adf`:
  `bootstrap_shop`'s fast phase failed every 15 min at the inventory step with
  `[12019008] ... product_ids ... must contain product IDs accepted by this endpoint`).
  The vendor rejects the whole request when one id in it is not accepted, and
  `sync_inventory` re-raises by design (#1948), so `fast_done_at` was never set.
  1. **Deleted and draft products are not sent.** `_synced_product_ids_fn` drops products
     whose `products.status` is `DELETED` or `DRAFT` (case-insensitive) and logs
     `sync_inventory_products_excluded_by_status` with counts. The enum is the bundled 202309
     OAS (`tts-openapi-guide`, `references/oas/paths/product.json`: DRAFT, PENDING, FAILED,
     ACTIVATE, SELLER_DEACTIVATED, PLATFORM_DEACTIVATED, FREEZE, DELETED). The OAS does not say
     which statuses Search Inventory accepts, so only the two that cannot hold stock are
     excluded. Every other status, and an empty or unknown one, is kept.
  2. **A rejected page is bisected.** Halves are retried recursively until each rejected id
     stands alone. A half whose sibling's answer already proves it holds the rejected id is not
     re-called, so one rejected id in a page of 30 costs at most 10 extra calls. Each rejected
     id is logged `sync_inventory_product_skipped` (`shop_id`, `product_id`, `error_code`) and
     the rest of the page syncs. `SyncOutcome.skipped_product_ids` counts skipped ids and is
     in `poll_step_outcome`; it does not change `ok`.
  3. **The extra calls are bounded twice.** At most 10 per step (`INVENTORY_BISECT_MAX_CALLS`).
     Each also takes a token from its own rate-limiter bucket
     (`/product/202309/inventory/search:isolate`, 10 / 60 s). A separate bucket on purpose:
     drawing from the step's bucket would exhaust it after one bad page, and the next poll or
     bootstrap within the minute would be skipped or made to sleep by
     `_backoff_if_rate_limited`. The first refusal stops bisection for the step without
     another `acquire` (a refused `acquire` still INCRs Redis). Ids left unresolved then are
     skipped as a batch (`sync_inventory_batch_unresolved`), not raised; the snapshot repeats
     every cycle.
  4. **Everything else still raises.** Any other `TikTokAPIError`, a pagination error and a
     non-dict response raise as before (#1948's two tests unchanged). A step where not one call
     was accepted also raises the first 12019008: that is the #1948 shape (a request the
     endpoint refuses outright), not "a few bad ids".
  5. **TikTok exceptions pickle.** `TikTokAPIError` (and subclasses), `TransportGuardError`
     and the two `TikTokPaginationError`s define `__reduce__` over their constructor
     arguments, so Celery's result backend stores the real error instead of an
     `UnpickleableExceptionWrapper`.
  `services/execution/inventory_leakage.py` calls Search Inventory with `sku_ids` only, outside
  the poll; it is unaffected and unchanged. Work: P59.

- **D70** — Data platform for multi-shop / multi-platform cold start and training (owner,
  2026-10-20; grill `docs/product/data-platform/GRILL_LOG.md`, D1–D16, PR #2147, brought onto
  this branch by merge `aa70ce86`). The grill's numbers are kept as sub-items: D70.1 = grill D1
  … D70.16 = grill D16. Because the grill surveyed `main`, the branch was re-checked:
  `docs/product/data-platform/GAP_MAP_FASTTRACK.md`. What already exists here is not rebuilt —
  product versions (D30.1a, `product_snapshots`), before/after values on Juli writes (P8-C,
  `run_write_values`), webhook re-reads 15/16/18/39/63 (D30.4), revert re-check, per-shop
  fan-out (P1-B). The webhook question of D70.11 (2) is answered in
  `docs/product/data-platform/P0_TIKTOK_WEBHOOKS.md`: no webhook for price, SKU add/remove,
  seller deactivate/delete or coupons, so those stay on `update_time_ge` polling.
  ADRs: 112 ingestion platform (D70.1–3, 7, 8, 14, 15), 113 shop data (D70.4–6), ADR-107
  amended (D70.9, 11), 114 experiments (D70.10), 115 training data and model gate (D70.12, 13).
  Work: P60.
  **D70 owner answers (2026-10-20).** (a) Every new randomisation needs seller consent (ADR-114):
  `apply_groups` / `create_ops_group` stop drawing; old `card_groups` stay read-only history and
  feed the EB prior. (b) SKU stock is not in the version hash — it goes to `inventory_daily`; the
  `product_changes` `update_time_ge` poll runs every 15 min outside the D27.3 gate (ADR-113).
  (c) Every other "owner flag" default in ADR-107 amendment / 112–115 (listed in LOG 2026-10-20)
  is accepted; individual numbers may be tuned later without a new decision.

- **D71** — Any connected shop runs end to end, nothing hardcoded, LLM text streams (owner,
  2026-10-20, after the read-only audit `docs/product/data-platform/AUDIT_ANY_SHOP_E2E.md`).
  1. **Agent reads are per shop (hotfix).** `services/agent/composition.py::build_read_resources`
     used the client shop A production credential + `PRODUCTION_AUTH_ID` for every non-sandbox shop (also
     `workers/tasks/content_runs.py`, `services/content_analysis/product_info.py`,
     `services/analytics_backfill/orchestrator.py`): a second shop's run read client shop A's catalogue.
     Use `resolve_read_credential_for_shop(shop_id)` and the credential's own merchant id; a
     two-shop test proves B never reads A. Shipped first, on its own.
  2. **Production writes per shop (P5) are built, flags stay off.** Per-shop write factory and
     resolver leg behind the existing ADR-085 gates (`PRODUCTION_WRITE_ENABLED`, kill switch, RLS
     boot check, attestation, per-mutation authorization). The owner turns it on per shop. Until
     then the seller is never told a sandbox write went live, and measurement does not read
     sandbox executions as real impact.
  3. **Token streaming in the run surface.** The agent adapter streams; `assistant.text.delta`
     (reserved by ADR-071 d.3) is persisted, relayed on the existing SSE and rendered with a
     typing caret in apps/demo. Card drafts and structured analysis stay non-streamed.
  4. **No hardcoding on production paths.** `DEMO_REFERENCE_SHOP_ID` beats replaced by per-shop
     jobs (the public demo display binding stays, ADR-094); literal merchant-id defaults removed
     (fail closed); a startup check makes missing flags / env loud; `client_shop_a_poll_beat` deleted;
     card reject route added.
  5. **One end-to-end two-shop test** from OAuth callback to `card_events` for a non-reference
     shop, on real Postgres with recorded fixtures.
  Work: P61 (A hotfix, B P5, C streaming, D cleanup, then E end-to-end).

- **D72** — Supabase egress back under the free plan (owner, 2026-10-21; 7.0 / 5 GB this
  cycle, ~270 MB/day). Evidence (`pg_stat_statements` on production, 2026-10-21): ~300 full
  `pg_dump`s (two per deploy, ~4 deploys/day); `SELECT analytics_performance_intervals.*` whole
  table ~1,770 calls and `silver.orders` whole table 409 calls; `processed_events` is the largest
  table (64 MB) and is copied by every dump; `pgbouncer.get_auth` 514k (connection churn). Stay on
  the free plan; fewer deploys until the fix ships. Work: P62.
  1. **Fewer dumps.** `safe-alembic-upgrade.sh` dumps only when a migration is pending; the
     fast-track `backup` job runs only when the deploy carries a migration (or `force_backup`);
     one scheduled dump per day on the VPS keeps the recovery point.
  2. **`processed_events` retention** beyond the dedup window (named constant), daily ops job.
  3. **Scoped reads.** The whole-table `analytics_performance_intervals` / `silver.orders`
     SELECTs filter by shop + date range (and columns).
  4. **Less connection churn** in workers (pooled engine instead of a connection per task).
  **D72 timeline (owner, 2026-10-21).** The cycle resets 2026-10-26; the grace period ends
  2026-11-16. The next cycle must stay under 5 GB (budget ~160 MB/day, target < 100 MB/day incl.
  dumps). P62 ships alone as soon as it is green (by ~Oct 24), not bundled with P61-B/D. Deploys
  before Oct 26 land in the already-exceeded cycle, so they cost no extra. Scheduled VPS dump
  cadence is env-configurable, default every 3 days. Checkpoint 2026-10-28: if daily egress is
  still > 160 MB/day, upgrade to Pro before 2026-11-16.
  **D72.5 (owner, 2026-10-21).** `/v1/demo/analytics` is retired: apps/demo no longer renders
  its envelope (pages read `/v1/demo/analysis`; the only call was the "Làm mới Demo" refresh,
  result unused) and its only regular caller was the Uptime Check (disabled 2026-10-21). The
  route, its client code, and the client shop A-only beats `mock-analytics-hourly-reconcile` and
  `analytics-backfill-topup` are removed if nothing else consumes their output (P61-D); the
  Uptime Check probes `/health` only. Supersedes the "keep demo_analytics.py" line of ADR-112 §6.5.
  **D71.6 (owner, 2026-10-21).** Merchant ids are NOT hardcoded and NOT configured in env.
  Every merchant identity comes from the connect flow: the credential row's own
  `merchant_authorization_id`, verified against `GET /authorization/{v}/shops` by
  `credential_binding` (distinctness + trust-on-first-use, no pinned ids). The sandbox is the
  credential whose capability is `sandbox_write`, plus the vendor-verified binding, never a
  comparison to a configured id. Supersedes D71.4's `TIKTOK_PRODUCTION_MERCHANT_ID` /
  `TIKTOK_SANDBOX_MERCHANT_ID` requirement (P61-G; migration 099 adds the capability lookup).
  **D71.6a (owner, 2026-10-21).** A sandbox collision is a non-sandbox credential of a DIFFERENT
  shop sharing the sandbox row's merchant id or shop cipher (`o.shop_id <> c.shop_id`), not any
  credential. Production fact: the sandbox shop holds `sandbox_write` (merchant A) and its own
  `seller_connect` (OAuth open_id B) with one cipher; 099 would have refused it and broken every
  agent run. The 2026-08-18 invariant (a sandbox row reaching another shop) is unchanged. Migration 100.

- **D73** — Shopee ISV, second rejection: the reviewer gets a **live** TikTok Shop connection
  (grill, owner, 2026-10-21). Shopee's reply: "a mock version or simulated data alone is not
  sufficient … prepare a trial account with an existing TikTok Shop connection … does not
  necessarily need to be connected to a real customer's shop. However, it should demonstrate the
  product's actual working integration rather than only simulated interfaces or predefined
  results." The D42 amendments (sample shop "Cửa hàng Mẫu Hoa Mai", browser simulation) are what
  was rejected. Supersedes D42 items 3–4 and both D42 amendments **for the reviewer role**.
  1. **Shop (Q1/Q2).** `shopee-review@app-juli.com` is pinned via `REVIEWER_SHOP_ID` to Juli's own
     TikTok Shop **sandbox** shop (`1862f13b…`, the `sandbox_write` shop, VN). The identity mask is
     **off** for a sandbox pin (our shop; the reviewer must see the real TikTok shop name and ids);
     masking stays for any other pin. The reviewer sees the connection (status, authorised at,
     scopes), the last sync time and a "Sync now" that enqueues `poll_shop` for the pin only.
  2. **Data (Q3).** Probe first (S0): confirm a read credential exists for the sandbox shop in
     production (re-authorise the *write* seller through seller OAuth if not, so reads and writes
     share one catalog — #1290), hand-create ~5 products on the TTSPC sandbox page under that
     seller, generate ~20 orders with `tts_open_toolkit`, call shop / product performance once.
     Analytics non-empty → full analysis on the sandbox. Empty → analysis on live orders /
     products / inventory, and Analytics panels show an honest empty state naming the cause;
     never bundled or predefined data.
     **D73.2a (owner, 2026-10-21).** Production fact: the sandbox shop holds only its
     `sandbox_write` row (merchant `7658096633384781588`); the `seller_connect` row was deleted
     before deploy `…0737Z`. The `sandbox_write` credential may **read and be polled for its own
     shop only** (the shop its row is bound to, verified by `credential_binding`) — a narrow
     exception, not a global `READ_CAPABILITIES` change; never for any other shop. One seller for
     reads and writes closes #1290. Tests: own-shop read, other-shop refusal, pollable, production
     read path unchanged.
  3. **Execution (Q4).** Real: the production-seller write set (listing edit, image upload; no
     price or inventory) through the normal approve → execute path on the `sandbox_write`
     credential, followed by a TikTok read-back shown to the reviewer as confirmation.
  4. **Sample mode (Q5).** Removed for the reviewer role only: no sample shop, no browser
     simulation, no "Mô phỏng" labels in a sandbox-pinned session. Anonymous demo visitors keep
     the sample replay (ADR-094 anonymous door).
  5. **Guarantee (Q6), server-side, fail closed.** (a) `reviewer_gate` refuses any shop but the
     pin; reviewer writes exist only if the pin holds `sandbox_write`, and a pin holding
     `production_read` or a `production_write_shops` row disables them loudly. (b) A request with
     the reviewer claim builds only `SandboxWriteClientFactory`; the production write path refuses
     it. (c) Tests: reviewer execute on another shop → 403, no client built; reviewer execute on
     the pin → exactly one sandbox client on the sandbox merchant; production pin → writes off;
     seller session cannot reach reviewer-only routes. Writing to the sandbox is allowed (owner).
  6. **Wording (Q7).** Form and reply say it plainly: Juli's own TikTok Shop **sandbox (test)**
     shop, OAuth-connected, every screen fetched live, approved changes really written and read
     back; the sandbox is used so a reviewer never changes a real seller's shop.
  7. **Delivery (Q8).** P64 on `fasttrack/p64-reviewer-sandbox-live`: S0 probe (owner + lead),
     S1 backend, S2 demo frontend, S3 docs, S4 deploy + fresh-browser walkthrough, then the owner
     resubmits. ADR-111 amended.

- **D73.3 / D73.4 (owner, 2026-10-22)** — post-deploy walkthrough of P64 as `shopee-review@`. The
  live connection passed (real shop, "Đã kết nối", authorised 17/08/2026, 22 scopes, "Đồng bộ ngay"
  → 202), but two gaps remained against Shopee's "actual working integration rather than simulated
  interfaces or predefined results": (a) Trang chủ / Phân tích showed GMV 0 / 0 đơn because the
  ADR-108 report is built from TikTok Analytics (A-34), which a sandbox returns as zero; (b) the only
  card was the legacy `seller_center` card (not executable), because executable cards need
  traffic. Seeding analytics would be fabricated data and is refused.
  1. **D73.3 data.** For a `sandbox_write` shop whose A-34 rows are all zero, GMV / orders / AOV and
     product ranking come from the shop's real synced paid orders, labelled "Tính từ đơn hàng
     TikTok"; traffic funnel stays honestly empty; real shops unchanged. Quick scan selects the
     sandbox's products by real orders and emits title / description cards (executor `juli`).
     The legacy card's "Lý do" is Vietnamese. The connection card shows the TikTok shop code, never
     the internal cipher.
  2. **D73.3 create product.** A "Tạo sản phẩm" card: Juli really creates a listing on the TikTok
     sandbox (Product API chain: categories → prerequisites → attributes → image upload →
     `POST /product/202309/products` → read-back), with **OpenAI (real call) suggesting the
     category** from TikTok's candidate list. Sandbox shop only — never in the production write
     allowlist or a seller's tool set (D13 unchanged for sellers). The Services text says so.
  3. **D73.4 workflows.** The reviewer goes through the repo's real agent workflows and SSE exactly
     like a seller: Duyệt on a listing card starts the `optimize_product` agent run (OpenAI drafts,
     steps stream in "Đang thực hiện", writes through `SandboxWriteResources`); product creation
     is a new `create_product` workflow + tool registered only for the sandbox shop. The
     synchronous P64 execute path leaves the UI. Owner confirmed (2026-10-22) every required secret
     (OPENAI / LLM / agent flags / TikTok app) is in `juli/api/production`.
  4. **D73.4 integration (2026-10-22).** On the sandbox pin a run that wrote to the sandbox shop
     is shown as what happened — "Đã ghi lên TikTok" (card, run header, queue) and "Đã ghi lên shop
     sandbox TikTok của Juli" (result) — never "Đã chạy thử"; sellers keep P61-B's label. The
     reviewer sets the stability bands and rules ("Đặt ngưỡng", "Sửa quy tắc") like a seller:
     `PUT` / `DELETE /v1/demo/rules/{rule_key}` are sandbox-pin-only reviewer routes
     (`SANDBOX_RULE_ENDPOINTS`, 403 `sandbox_only` + audit elsewhere); masked / sample reviewers
     stay read-only.
     **Amendment (P70, owner, 2026-10-28): reviewer may Hoàn tác on the sandbox pin.**
     `POST /v1/demo/runs/{run_id}/revert` joins `SANDBOX_RUN_ENDPOINTS` (403 `sandbox_only` +
     audit on any other pin; never production, never client shop A), only for a run the reviewer started
     (P66; another run is 404), audited `reviewer_sandbox_revert`. The revert is a new run that is
     the reviewer's and stops at the same confirmation before any TikTok write, then writes
     through the same sandbox leg as Duyệt. "Giữ thay đổi" and Seller Center "applied" stay off.

- **D76** — Client data lanes, consent and model split for the NDA with client shop B (grill, owner,
  2026-10-26; log `docs/product/client-data-compliance/GRILL_LOG.md` D0–D9) →
  [ADR-116](../docs/adr/116-client-data-lanes-consent-and-model-split.md). Client lane = any
  non-public client data (API, sub-account exports, Connector, client files); public scrapes,
  including a client's own listing, are public lane. `data_use_consents` with scopes `service`
  (from the contract / ToS), `llm_processing` (from the approved sub-processor list),
  `pooled_training` (separate opt-in, default off; client shop A on). Public model + per-client layer;
  withdrawal falls back to the public model and deletes the layer, no retraining. Payload allowlist
  and per-shop HMAC `buyer_id` on every raw write incl. the ingest gateway. OpenAI: two fixed
  projects (`juli-internal`, `juli-client-data`), keys from Secrets Manager, one gate in the
  adapter, `llm_call_log`. Shop writes only on a shop member's click, exact match, 72 h expiry.
  No non-public client data in Juli Ops / Connector / Supabase / Hetzner before the client approves
  a sub-processor list covering them. Blocks phase 2 (ISV approval); merged only after P68 deploys.

- **D77** — The partner reviewer gets two pins: Client shop A masked (default) + the sandbox shop (owner,
  2026-10-29, P74-A). Shopee rejected the ISV application again: "Your business product has to be
  live, with existing e-commerce integrations that are identifiable via a provided trial account";
  the sandbox shop alone (D73, "SANDBOX…" name) reads as unfinished. `REVIEWER_SHOP_IDS=<client shop A
  shops.id>,<sandbox shops.id>` (first = default; wins over `REVIEWER_SHOP_ID`). The reviewer opens
  on client shop A **masked, read-only, simulated Duyệt / Thực thi** (D42 as written) and switches in the
  shop menu (`X-Shop-Id`) to the sandbox shop for live writes (D73 / D73.4 / P70). Each pin is
  classified on its own; mask, simulation and every sandbox-only refusal follow the selected pin.
  Hard invariant: nothing the reviewer does writes to client shop A -- runs, rules, Hoàn tác and "Đồng bộ
  ngay" are 403 `sandbox_only` there (`tests/unit/test_reviewer_two_pins.py`). The masked shop's
  name is `Shop TikTok (ẩn danh)`, products `Sản phẩm NNN`, videos / LIVE `Video NNN` / `LIVE NNN`,
  ids `an-<kind>-…` / `id-…` -- never "demo" (Shopee reads "demo" as not live); the seller / ops
  analytics mask keeps ADR-038's names. Contract `fasttrack/contracts/p32-reviewer-access.md`
  (D77 amendment).

- **D78** — Juli's AI output is structured and faithful (owner, 2026-10-29, "accept all" on the
  P76 plan). Seven steps, in order: **(1)** strict tool schemas (P76-1); **(2)** coded run-panel
  narration; **(3)** description skeleton + edit operations; **(4)** post-validator, must-keep
  facts and drift check, with one retry; **(5)** TikTok `diagnose_optimize` scoring before the
  write and Đo lường after; **(6)** shop voice profile + prompt v4; **(7)** brand-name scrub.
  1. **Title minimum 40 characters** for new listings AND edits (TikTok
     `TITLE_LESS_THAN_40_CHARACTERS`).
  2. **Run-panel narration is a coded Juli status line only** -- no free model text reaches the
     seller in the run panel.
  3. **A listing already over limits is refused and left unedited**: description over 10 000
     characters, or title over the maximum. Juli never "fixes" it by a partial edit.
  4. **The drift threshold ships as config in `shop_rules`**, log-only on the first tag (no
     refusal until the owner turns it on).
  5. **An unconvertible strict tool schema fails the CI registry test, never the running app.**
     Every tool goes to OpenAI with `"strict": true` and `strict_schema.to_strict(input_schema)`;
     `tests/unit/test_agent_strict_tool_schemas.py` fails on a schema `to_strict` cannot convert,
     while the adapter only logs `strict_schema_unconvertible` and sends that one schema
     non-strict. Under strict mode the model sends `null` for an optional field it leaves out;
     `ToolSpec.parse_input` treats that `null` as the field default.
  - **D78.2 as built (P85, 2026-11-02).** The model reports codes through the runner's own
    strict `report_status` tool (not a `text.format` final answer: that would constrain every
    turn's text and arrive only after the seller's decision); Juli writes the line and emits it
    as `workflow.status` with an optional `status_code`. Model text is kept in the conversation
    for audit (Juli Ops) and never emitted; a stored `assistant.text` of an older model-driven
    run renders nothing in the run panel.

- **D82** — Shopee shop view from broad to precise for client shop B (owner, 2026-11-03, grill after the
  Client shop B meeting of 03/11). Full record: [ADR-120](../docs/adr/120-shopee-precise-shop-view-profit-floor-and-sources.md).
  1. Client shop B data may live on the hosted backend (sub-processor approved, no re-verification needed); C13 / D8 lifted for client shop B only.
  2. Nav: Tổng quan / Phân tích / Sản phẩm (+ sub-tabs) / Quyết định; Cài đặt in the avatar menu.
  3. Tổng quan = GMV tree × sources (traffic; price lever; ads as overlay) × products.
  4. The client shop B executive's five numbers (% giảm giá, doanh thu thêm / chi thêm, biên cuối, số đơn,
     AOV) in VND and %, plus a spend cap, head every view and card.
  5. Ranking kept and extended: source chip, "Xếp theo" switch, rows add up.
  6. Red line = floor price per SKU (absolute / operating); max discount derived from it.
  7. Ads carry a purpose (hien_thi / luot_vao_shop / chuyen_doi / ra_mat).
  8. Key list: up to 5 core keywords per product.
  9. Seller inputs imported from a template, versioned and restorable.
  10. Connector may open Seller Centre report pages itself on a schedule (read-only, own session,
      stop on CAPTCHA); allowed-pages list updated. No third-party Shopee tools.

- **D83** — Models and the buyer simulation in the Shopee recommendation loop (owner, 2026-11-03).
  Full record: [ADR-121](../docs/adr/121-shopee-models-simulation-and-learning-loop.md).
  1. Ranking = gap to the month's targets (furthest-behind KPI weighted) at P25, filtered to Δprofit ≥ 0,
     no SKU below its floor, spend within cap; no targets → ΔGMV P25 (contract §11).
  2. Every proposal freezes its predictions; finished cards calibrate the lift model per change_kind and
     score coverage; approvals / dismissals only feed acceptance statistics.
  3. juli-sim-pilot is a prior and pre-screen, gated per change_kind; stays local; exports priors/v1.
  4. Client shop B Seller Centre data may calibrate the simulation and client shop B's own forecasts; never pooled.
- **D84** — Tự tạo phương án estimates follow the lever (owner, 2026-11-05, after the client shop B Ops bug sweep).
  1. The predicted gain scales with the lever's size for every kind, not only price: voucher discount ÷ AOV
     against a 5 % reference (0–2× the prior), gift cost ÷ AOV, add-on % off, combo / set discount, commission change.
  2. Only orders that qualify count (minimum spend share; none qualifying → no gain).
  3. A cap (usage limit, flash-sale units, per-order limit) scales gain and cost together: min(1, limit ÷ expected).
  4. Price effect is capped (+100 % for a cut, −90 % for a rise, flatter above 30 %); ΔGMV never below −the scope's GMV.
  5. Effect period = the change's own days up to 90; cost scales with the same days.
  6. "Ẩn listing" shows the lost 30-day GMV and profit as certain.
  7. Follower / new-buyer and livestream vouchers are refused ("Chưa có dữ liệu đơn theo loại voucher này để ước tính.")
     until order lines record the voucher type.
  8. "Đổi giá niêm yết" % is a ± change, + = price up, labelled "Thay đổi"; past start dates stay allowed.
- **D85** — Shopee data you can trust before TikTok parity (owner, 2026-11-09, grill after verifying 0.3.10).
  Full record: [contracts/p97-shopee-data.md](contracts/p97-shopee-data.md).
  1. Shopee data first; the 9 Nov one-shell plan stops after its Monday write-downs; P94 / P95 wait.
  2. One GMV basis: headline = Shopee shop totals, splits and Δ from order lines scaled to them; one window
     and anchor; one AOV (shop GMV ÷ shop orders).
  3. Connector posts placed and confirmed; Quảng cáo shows placed, everything else confirmed.
  4. Plan totals independent of which options are present and their order; base frozen per draft plan.
  5. Connector reads shop totals, order lines + income, product period, ads per product; files are fallback.
  6. Approval queues a fill job; the Connector opens and fills the create page, the person saves, the new id is
     captured. Voucher → Combo → Quảng cáo → Affiliate, each after a read-only recon of its form.
  7. Local p96 Connector work ships as 0.3.11 on top of production 0.3.10.
  8. So sánh shows before → after for GMV, biên, đơn, AOV, CTOR, CTR, lượt xem.
  9. Headline estimate = P50 with the P10–P90 range on every screen.
  10. Tự tạo phương án compares and runs many strategies: one table picker, one card with many targets,
      P94 groups brought into P97 ("Chạy cùng nhau").
  11. Combo khuyến mãi reshaped to Shopee's tiers; Listing combo mới its own kind; ads levers = Shopee's
      edit form (budget ≥ ₫100.000, ROAS), keyword bids removed.
- **D86** — TikTok Shop parity on one product for Shopee and TikTok (owner, 2026-11-15, grill T1–T18).
  Full record: [contracts/p101-tiktok-parity.md](contracts/p101-tiktok-parity.md). Lifts D85.1; supersedes
  the 9 Nov plan (#2264) where they differ.
  1. Everything dynamic and automatic: no per-shop config, no hand-run backfill, no shop id in source.
  2. One account → many businesses → many shops on many platforms; shop gate + unified business gate.
  3. Four layers (raw → mapper → canonical → versioned computed); `shopee_*` names renamed and dropped.
  4. One metric registry; headline GMV = platform-reported, profit and margins on net revenue.
  5. Capabilities per platform in code: `can(platform, capability) → api | connector | none`.
  6. Seller approval is the only human decision (cards and Tự tạo); API writes automatic and verified;
     Connector fills, seller clicks Lưu; groups all-or-nothing within 15 min.
  7. On TikTok the Connector only does actions with no TikTok write endpoint (core/ + platform packs).
  8. Pause and resume automatically on lost access; 14 days → plan expired.
  9. Phases W0–W6 + P5; S1 owns registry/renames/Connector split, S2 sample shops, TikTok session W0–W6.

- **D73 amendment (batch-1201 PR 1) — a reviewer on the TikTok sandbox and the Shopee sample shop
  does what a real seller does** (owner, 2026-12-01; decisions #159 Q5, #160, #174, #177, #180,
  #181). Replaces the sample pin's reviewed route table (P100 S2-F / S2-G, the "hidden screens
  stay refused" part at the API level) and "the sample pin has no Gửi / no AI cover or
  description draft". Code: `api/reviewer.py`; test `tests/unit/test_reviewer_seller_routes.py`.
  1. **Open.** Every day-to-day seller route is admitted on both pins. The sandbox writes to the
     TikTok sandbox; the sample shop writes Juli database rows only (no Connector fill job, no
     platform client in the request or the worker). A Shopee-only route still answers 409 on the
     TikTok sandbox.
  2. **Closed to reviewers on all three pins (#180).** Connecting a TikTok or Shopee shop;
     account deletion, privacy and consent changes; business invites and members and accepting a
     shop invite; Connector pairing codes and tokens (list and revoke); all Juli Ops.
  3. **Held (refused until the owner decides).** `GET /v1/me/privacy`, `GET /v1/me/export`, the
     business list, the TikTok debug connection check, Connector ingest status; board reset and
     the external import (their own owner check refuses a reviewer and the sample shop); "Đối
     chiếu ngay" (refuses a reviewer, queues Connector work).
  4. **Queued work (#174).** A reviewer's request marks the tasks it publishes; the worker's
     write paths refuse every shop but Juli's sandbox. The sample pin never falls back to the
     TikTok sandbox.
  5. **AI drafts (#181).** One live draft per product per type: title (as before), cover and
     description on the sample shop; content upload and redraft on a live pin. Masked unchanged.
  6. **Masked pin** unchanged in this PR.
  7. **Slice 4 (owner 2026-12-01, #49-#58).** Opened: the data export (`GET /v1/me/export`, own
     account + the selected live pin's shop; masked and no pin refused; draft-limit rows left out
     of every export), board reset and the imported cards for the sample reviewer on the sample
     shop. Still held: privacy read, business list, TikTok debug check, Connector ingest status,
     the Connector re-check. Closed by name: "Hoàn tác: điền lại" (the fill is off for reviewers;
     `/v1/demo/connector-fill` says off). Duyệt on a sample agent card: 403 `sample_agent_card`
     before any run. A sample pin needs `shops.kind = 'sample'`; nothing it does resolves a TikTok
     credential. Sandbox writes opened here are audited `reviewer_sandbox_write`. AI drafts (5
     above) are counted per reviewer account: one success or three model calls per product per
     type, the first content draft after Duyệt included. Kept as named exceptions: own runs list
     and Hoàn tác of own runs (P66 / P70), create-product cards (P64), sample `all_shops` export
     of the sample shop only.
