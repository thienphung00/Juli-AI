// batch 7 (7-B): synthetic Shopee ads answers for the ads types beyond DVHT Sản phẩm. Values are made
// up; only field names and request shapes come from the Chrome checks. No shop, campaign or product
// of a real shop appears here.

// shape: field-level note 2026-12-07, raw capture pending (Shop+ and Livestream entries: see the
// capture_cache extras below)
// homepage/query entries of the other ads types (list campaign_type shop_homepage / live_stream_homepage /
// product_gms): title, type, state, campaign{campaign_id, daily_budget, ...}, report{...}; money x100 000.
export const adsEntry = (id: number, type: string, over: Record<string, unknown> = {}) => ({
  title: `Chiến dịch ${id}`,
  type,
  state: "ongoing",
  campaign: { campaign_id: id, daily_budget: 8_000_000_000, total_budget: 0, start_time: 1_790_000_000, end_time: 0 },
  report: {
    impression: 1_000,
    click: 40,
    cost: 5_000_000_000,
    broad_gmv: 20_000_000_000,
    broad_order: 3,
    direct_gmv: 10_000_000_000,
    direct_order: 2,
    ctr: 0.04,
    cpc: 125_000_000,
    broad_roi: 4,
    direct_roi: 2,
  },
  ...over,
});
export const adsList = (entries: unknown[]) => ({ code: 0, msg: "OK", data: { total: entries.length, entry_list: entries } });

// shape: capture_cache shopee-ads-shopplus-detail 2026-12-08
// shop/manual/list_keyword_with_recommended_price {campaign_id} -> data: a flat list of
// {bid_price, keyword, match_type, state, recommended_price}; money x100 000. Values synthetic.
export const shopKeywordSettings = {
  code: 0,
  msg: "OK",
  debug_detail: "",
  validation_error_list: null,
  data: [
    { bid_price: 150_000_000, keyword: "áo thun nam", match_type: "exact", state: "normal", recommended_price: 180_000_000 },
    { bid_price: 120_000_000, keyword: "áo polo", match_type: "broad", state: "deleted", recommended_price: 100_000_000 },
  ],
};

const zeroMetrics = {
  broad_cir: 0, broad_gmv: 0, broad_order: 0, broad_order_amount: 0, broad_roi: 0, checkout: 0, checkout_rate: 0,
  click: 0, cost: 0, cpc: 0, cpdc: 0, cr: 0, ctr: 0, direct_cr: 0, direct_cir: 0, direct_gmv: 0, direct_order: 0,
  direct_order_amount: 0, direct_roi: 0, impression: 0, avg_rank: 0, product_click: 0, product_impression: 0,
  product_ctr: 0, location_in_ads: 0, reach: 0, page_views: 0, unique_visitors: 0, view: 0, cpm: 0,
  unique_click_user: 0, voucher_amount: 0, voucher_sales: 0, atc: 0, atc_rate: null, sov: 0,
};

// shape: capture_cache shopee-ads-shopplus-detail 2026-12-08
// report/get {campaign_type:"shop", agg_type:"keyword", filter_params:{campaign_id}, need_ratio:false} ->
// data: a list of {ratio, key (the keyword), metrics{...the list report's keys}}; money x100 000. Values synthetic.
export const shopKeywordReport = {
  code: 0,
  msg: "OK",
  debug_detail: "",
  validation_error_list: null,
  data: [
    {
      ratio: null,
      key: "áo thun nam",
      metrics: {
        ...zeroMetrics,
        impression: 800,
        click: 30,
        ctr: 0.0375,
        cost: 4_000_000_000,
        cpc: 133_333_333,
        broad_gmv: 16_000_000_000,
        broad_order: 2,
        broad_roi: 4,
        direct_gmv: 8_000_000_000,
        direct_order: 1,
        direct_roi: 2,
        avg_rank: 3.5,
      },
    },
    // a keyword the settings no longer hold keeps its figures
    { ratio: null, key: "áo cũ", metrics: { ...zeroMetrics, impression: 10, click: 1, ctr: 0.1, cost: 100_000_000 } },
  ],
};

// shape: capture_cache shopee-ads-shopplus-detail 2026-12-08
// homepage/query shop_homepage entry: type shop_manual, subtype null, manual_shop_ads{...}. Values synthetic.
export const shopPlusExtra = {
  manual_shop_ads: { tagline: "x", target_audience: { target_audience_type: "auto", group_list: null }, upgraded_from_manual_product: false },
  manual_product_ads: null,
  live_stream_ads: null,
  subtype: null,
};

// shape: capture_cache shopee-ads-livestream 2026-12-08
// homepage/query live_stream_homepage entry: type live_stream, subtype "live_stream_homepage__<objective>[__simple]",
// live_stream_ads{time_slot_list[{start_time, end_time}] (seconds after local midnight), objective, ...}.
export const livestreamExtra = {
  live_stream_ads: { time_slot_list: [{ start_time: 72_000, end_time: 79_200 }], objective: "max_gmv", mcn: null, target_broad_roi: 0, roi_two: null },
  manual_shop_ads: null,
  manual_product_ads: null,
  subtype: "live_stream_homepage__max_gmv__simple",
};

// shape: request bodies + field names 2026-12-08, response bodies pending
// product/gms/list_item_product_performance answer, assumed to be the group campaigns' table
// (data.result_list[]{item_id, name, report{...}}) until a live automatic campaign is recorded.
export const gmsProducts = {
  code: 0,
  msg: "OK",
  data: {
    result_list: [
      { item_id: 111, name: "Sản phẩm A", report: { impression: 600, click: 25, cost: 3_000_000_000, broad_gmv: 12_000_000_000, broad_order: 2 } },
      { item_id: 222, name: "Sản phẩm B", report: { impression: 400, click: 15, cost: 2_000_000_000, broad_gmv: 8_000_000_000, broad_order: 1 } },
    ],
  },
};
