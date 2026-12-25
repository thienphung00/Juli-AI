# ADR-126: ShopeeAnalytics is read by the Juli Connector, in the seller's browser, without login

**Status:** Accepted (owner decision D601, 2026-12-23; Q234–Q237, Q239, Q240). Supersedes ADR-119 §3 only.
**Date:** 2026-12-23
**Related:** ADR-119 (Shopee keywords; §3 "collection is the owner's" is replaced here, the rest
stands), ADR-117 (public market lane), ADR-116 (data lanes), D493 (the "later, after a terms check"
half is replaced by D601), D583 (Connector versions), D600 (one upload route), D602 (category band),
ledger item ETL-I4. Platform capture: `work/batch-1222-w4-market/evidence/sa-platform-capture-20261223.md`
(private workspace, 2026-12-23).

## Context

ADR-119 §3 made shopeeanalytics.com (SA, a third-party site, not Shopee) data the owner's manual
work: the owner looked keywords up in their own browser and uploaded the result weekly. That step
does not scale past one shop. A logged-out capture (2026-12-23) shows that SA's market tool page
`/vn/search/market?keywords=<kw>` loads its data with one GET,
`/api/market/index.php?q=<kw>&limit=20&offset=0&sort=revenue_all`, which answers without login. The
keyword tool gives 5 anonymous lookups a day per browser, then shows a login box and an empty
table.

## Decision (D601)

1. **The Juli Connector reads SA pages automatically, without login, in the seller's own
   browser.** Juli's servers (and Claude) never fetch SA. The owner accepts the site-terms risk.
2. **The CSV upload (ETL-I1) stays** as a second route into the same raw table.
3. **What is read (Q236).**
   - The market tool, **page 1 (20 rows) per due keyword**, at most `SA_MAX_KEYWORDS_PER_RUN`
     (12) a day, one background tab at a time, weekly per keyword.
   - Keyword lookups: **at most 4 a day**, one below the anonymous limit of 5. They were built in
     Connector 0.3.51 from the page's HTML summary card; see "Keyword half" below.
4. **How it reads (same pattern as the Shopee market reader, `background/market.ts`).**
   - The run opens the market tool page; the page makes its own call; a page hook keeps that
     answer. The Connector **never calls the endpoint itself, never clicks** (not "Xuất CSV"
     either) **and never logs in**.
   - The answer is trimmed in the page to an allow list (below); any other field is dropped.
   - A wall (a challenge page, a login page, HTTP 403 / 429 / 503, a 2xx answer that is not JSON,
     a non-`success` answer, an empty product list) ends the run with a back-off (72 h for a challenge or rate limit, 6 h
     otherwise; 503 counts as a challenge) and a `blocked` post. **A wall is never stored as zero
     demand.**
   - A JSON `success` answer of another shape (no product list, a row without `itemId` / `productName` /
     `price`, an implausible price scale) is `drift`: a `drift` post, and the reader stops for
     that Connector version.
   - Its own alarm and its own storage key (`saMarket`): a blocked or failed SA run never stops
     the Shopee readers or the Shopee market reader.
5. **Permission (Q234).** `https://www.shopeeanalytics.com/*` is an **optional host permission**
   only, never `host_permissions`, so an update does not disable the extension. The seller grants
   it once from the popup ("Cho phép đọc ShopeeAnalytics"). The hook and relay are registered at
   runtime (`chrome.scripting.registerContentScripts`, the hook in the MAIN world at
   `document_start`) only after the grant; there is no static manifest content script for the
   origin, because a manifest `content_scripts.matches` entry is itself a host permission (Q239,
   owner answer 2026-12-23: keep the runtime start).
6. **Server switch.** The reader runs only when the optional permission is granted **and** Juli's
   keyword answer (`GET /v1/ingest/market/keywords`) carries `sa_enabled: true`. A missing field
   means off, so a Connector that ships before the server side (phase 2) never posts to an
   endpoint that does not exist. **SA has its own due list** (Q240, owner answer 2026-12-23):
   phase 2 adds `sa_due_keywords` to that answer (the shop's own keywords not read in 6 days, a CSV
   upload counting as a read, never-read first, at most 12). The Connector opens only that list; a
   missing or empty list opens nothing. *Phase 2 note:* the interim weekly fallback on the products'
   keywords was deleted when the server side landed (Q240). The Shopee `due_keywords` list is not
   reused: the Shopee market reader's reads on the same day empty it.
7. **Version (Q235).** Ships in Connector 0.3.48 with t2's release (0.3.51 if t2 slips).

## The post contract (phase 2 builds the server side)

One post per keyword: `POST /v1/ingest/shopee/shopeeanalytics_market`, body (typed as
`SaMarketPost` in `apps/connector/src/platforms/shopee/sa-market.ts`; the backend mirrors it):

| field | type | meaning |
|---|---|---|
| `dataset` | `"shopeeanalytics_market"` | |
| `keyword` | string | the keyword the page was opened for |
| `collected_at` | `YYYY-MM-DD` | the GMT+7 date of the Connector clock when the page answered |
| `captured_at` | ISO UTC | the same moment |
| `source_version` | string | the Connector version |
| `outcome` | `ok` \| `blocked` \| `drift` \| `error` | |
| `reason` | string, optional | why not `ok`: `captcha`, `rate`, `unavailable` (503), `login`, `status`, `empty`, `not_json`, `sanPham`, `sanPham[].<field>`, `price_scale`, `http_<n>` |
| `data` | object \| null | the trimmed answer; **null unless `ok`** |

`data` holds:
- `sanPham`: up to 20 rows, **camelCase fields only** (the page sends each field twice; the
  snake_case twin is read only when the camelCase copy is missing): `itemId`, `shopId`, `catId`
  (digit strings), `shopName` (verbatim, shop-type suffix included; there is no shop-type field),
  `productName`, `productLink`, `catL1`, `imageUrl`, `price`, `priceMin`, `priceMax`, `priceCv`,
  `sold30d`, `sold7d`, `historicalSold`, `revenue30d`, `revenueAll`, `sales`, `salesWindow`,
  `rating`, `commissionRate`, `daysTracked`, `growth`.
  - Money is whole VND (no ×100,000 scale).
  - A null or missing value is null, never 0.
  - On an untracked row (`daysTracked` = 0), `priceMin`, `priceMax` and `priceCv` are sent as
    null (the page's 0 means "unknown"); `daysTracked` stays 0. A tracked row's 0 is real and kept.
- `toanCanh`: `soSanPham`, `soShop`, `tongDoanhThu`, `tongLuotBan`, `giaTrungBinh`,
  `giaThapNhat`, `giaCaoNhat`, `hhi`, `diemDaiDuongXanh`, `tyLeBanDuoc`, `hoaHongTrungBinh`,
  `hoaHongCaoNhat`.
- `topShop`: up to 10 of `{shop_id, shop_name, rv, c}`.
- `tuKhoa`: `goc`, `chuanHoa`, `mucKhop`, `daNoiLong`.
- `phanTrang`: `limit`, `offset`, `sapXep`.

Not sent: `mauPhanTich` (the 200-row sample), `theoKy30Ngay`, the page's metadata, and any field
not listed. Phase 2 lands each `ok` post in ETL-I1's raw table (`market_upload_raw`) with source
`shopeeanalytics_market` and origin `connector`, through the same intake function as the CSV
upload, behind the gateway's version gate and the shop's-own-keywords guard; `blocked` / `drift` /
`error` posts are recorded as such and write no rows.

## Keyword half (Q249, 2026-12-24; Connector 0.3.51)

Platform capture: `work/batch-1222-w4-market-2/evidence/sa-keyword-capture-20261224.md` (private
workspace; a fresh-day, logged-out lookup).

- **Read path.**
  - The Connector opens `/vn/search/keyword?keyword=<kw>` in a background tab, one at a time, logged out, with no clicks.
  - It reads the **server-rendered `#keyword-summary` card from the DOM**, not the planner:
    - the sentence gives monthly searches, difficulty `n/100` plus its word, the CPC range, the number of suggestions, the shown keywords and their total, the peak month and the "Cập nhật" date;
    - `ul.kw-related` gives each related keyword (linked or plain text) with its volume.
  - Numbers are read in the Vietnamese format ("18.100", "623 – 6.771 đ").
  - The page's own `POST /api/keyword_planner/` is only watched by a MAIN-world hook (`page/sa-keyword-hook.ts`), and its body never leaves the page:
    - logged out it answers `keywordtool: {total: 0, data: []}`, which is **"no data", never volume 0**, and does not decide the outcome;
    - a refusing status (403 / 429 / 503) or a 2xx answer without a `keywordtool.data` list (the 670-byte wall answer of 2026-12-23) is the wall;
    - so is the shown "hết 5 lượt" modal.
  - The hook and its relay (`content/sa-keyword-content.ts`) are registered at runtime under the same optional host (§5), on the keyword page only.
- **Outcome.**
  - **Behind the lookup wall** (the planner wall answer or the "hết 5 lượt" modal, reason `limit`), a card that still reads is **stored as `ok`** with `data.walled: true` and `reason: "limit"` (Q253, owner 2026-12-24; the server-rendered card does not use the quota, 2026-12-23 capture §4). The run goes on, and the page counts against the cap.
  - Behind the lookup wall with no readable card, or behind any other wall (`captcha` / `rate` / `unavailable` / `login`), the outcome is `blocked`, card or not, with the §4 back-off.
  - A missing card or `ul.kw-related`, missing monthly searches or "Cập nhật" date, or a number that does not read is `drift`: the reader stops for that Connector version.
  - A card for another keyword is `error`.
  - Only `ok` carries data.
  - Its own alarm and storage key (`saKeyword`). It waits while any other tab-opening run is busy and touches none of them.
- **Cap.**
  - Each page load spends one of the browser's 5 anonymous lookups, so at most **4 keyword pages per GMT+7 day per browser** are opened.
  - The count is kept per page opened, across runs the same day.
- **Due list and switch.**
  - The keyword answer (`GET /v1/ingest/market/keywords`) carries `sa_keyword_enabled` (Connector ≥ 0.3.51, the market switch, and `CONNECTOR_SA_KEYWORD` not off; independent of `CONNECTOR_SA_MARKET`) and `sa_keyword_due`.
  - `sa_keyword_due` holds the shop's own seeds with no keyword-page read (rows of source `shopeeanalytics_keyword_page`, walled reads included) in 6 days, never-read first, at most 4.
  - The Connector opens only that list; a missing or empty list opens nothing.
  - The Ops keyword collection upload stores no per-row keyword, so it does not count as a read.
- **Post contract.** One post per keyword: `POST /v1/ingest/shopee/shopeeanalytics_keyword`, typed `SaKeywordPost` (`apps/connector/src/platforms/shopee/sa-keyword.ts`; the backend's `schemas.SaKeywordPost` mirrors it):
  - `dataset: "shopeeanalytics_keyword"`, `keyword`;
  - `collected_at`: the GMT+7 date of the read, so the dedupe and the 6-day rule follow Juli's reads;
  - `captured_at`, `source_version`, `outcome`, `reason?`;
  - `data`: only when `ok`: `{volume, difficulty, difficulty_word, cpc_min, cpc_max, suggestions, shown_count, shown_total, peak_month: YYYY-MM, updated_on: YYYY-MM-DD, related: [{keyword, volume}] (≤ 50), walled: bool}`. Whole numbers. A part the card leaves out is null, never 0. `updated_on` is the page's own date (the data's age).
- **Storage.**
  - An `ok` post for one of the shop's own seeds lands **one** `market_upload_raw` row through `raw_intake.store_raw`:
    - source **`shopeeanalytics_keyword_page`** (its own, Q252; the Ops keyword collection upload keeps `shopeeanalytics_keywords`), origin `connector`;
    - keyed by the folded keyword and the collected day.
  - The row holds **one keyword-collection record** (ADR-119 format), so one reader serves both routes:
    - the seed's row carries volume, CPC and difficulty;
    - each related keyword is a row with its volume;
    - `total_volume` is the shown total;
    - beside them: `read_from: "keyword_page"`, `difficulty_word`, `suggestions`, `shown_count`, `peak_month`, `updated_on`, `walled`.
  - The guards are §6's plus a 0.3.51 floor (`sa_keyword_version`) and the dataset's own switch (`sa_keyword_disabled`).
  - `blocked` / `drift` / `error` store nothing; the log never carries the keyword.
  - A walled read is still a read: a walled card counts toward the 6-day rule.

## Consequences

- The weekly manual SA market step goes away for every shop whose seller grants the permission
  (one click per install). The CSV upload remains for the owner and for shops without it.
- The anonymous keyword quota belongs to the seller's browser: a seller who used it themselves
  makes the later keyword reads `blocked` that day. The cap of 4 leaves them one lookup.
- The site can change its answer or close the logged-out view at any time; the drift and wall
  rules turn that into a stopped reader and a visible `blocked` / `drift` outcome, never into
  zeros.

## Alternatives rejected

- **A required host permission:** Chrome disables the updated extension until each seller accepts.
- **A static manifest content script for the origin:** the same, since a content-script match is
  a host permission.
- **Fetching SA from Juli's servers:** refused by D601.
- **Logging in for the 100-lookup quota:** stores credentials and binds Juli to an account; out of
  scope.
