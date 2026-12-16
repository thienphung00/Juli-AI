import { describe, expect, it } from "vitest";

import manifest from "../public/manifest.json";
import pkg from "../package.json";
import { READER_DATASETS } from "../src/platforms/shopee/config";
import { ITEM_PERFORMANCE_ALIASES } from "../src/platforms/shopee/map";
import bodies from "../../../contracts/parity/connector_contract_bodies.json";
import minVersionParity from "../../../contracts/parity/connector_min_version.json";
import itemAliases from "../../../contracts/parity/connector_item_aliases.json";
import readerDatasets from "../../../contracts/parity/connector_reader_datasets.json";
import ads_keyword_daily from "./fixtures/contract/ads_keyword_daily.body.json";
import item_performance from "./fixtures/contract/item_performance.body.json";
import sku_performance from "./fixtures/contract/sku_performance.body.json";
import ads_campaign_daily from "./fixtures/contract/ads_campaign_daily.body.json";
import combo_settings from "./fixtures/contract/combo_settings.body.json";
import item_catalog from "./fixtures/contract/item_catalog.body.json";
import item_snapshot from "./fixtures/contract/item_snapshot.body.json";
import item_traffic_sources from "./fixtures/contract/item_traffic_sources.body.json";
import order_income from "./fixtures/contract/order_income.body.json";
import order_lines from "./fixtures/contract/order_lines.body.json";
import shop_health_daily from "./fixtures/contract/shop_health_daily.body.json";
import shop_traffic from "./fixtures/contract/shop_traffic.body.json";
import traffic_overview from "./fixtures/contract/traffic_overview.body.json";
import voucher_settings from "./fixtures/contract/voucher_settings.body.json";

// `contracts/parity/*.json` is emitted by the backend producers in scripts/contracts/producers
// (split Phase 2): the backend owns these values, the Connector must match them.

describe("Connector parity with the backend (contracts/parity)", () => {
  it("READER_DATASETS equals the backend's reader dataset map", () => {
    expect(Object.keys(readerDatasets).length).toBeGreaterThan(0);
    expect(JSON.parse(JSON.stringify(READER_DATASETS))).toEqual(readerDatasets);
  });

  it("the item-performance alias list equals the backend's (R0.C3)", () => {
    expect(Object.keys(itemAliases).length).toBe(5);
    expect(ITEM_PERFORMANCE_ALIASES).toEqual(itemAliases);
  });

  it("the new R0 datasets are gated at the backend's floor, never below the package version", () => {
    const [minor = 0, patch = 0] = pkg.version.split(".").slice(1).map(Number);
    for (const dataset of ["sku_performance", "ads_keyword_daily", "ads_keyword_settings"] as const) {
      const [, floorMinor = 0, floorPatch = 0] = minVersionParity.dataset_floors[dataset];
      expect(minor > floorMinor || (minor === floorMinor && patch >= floorPatch), dataset).toBe(true);
    }
  });

  it("the contract fixture bodies equal the backend's copies", () => {
    const here = {
    "ads_campaign_daily.body.json": ads_campaign_daily,
    "ads_keyword_daily.body.json": ads_keyword_daily,
    "combo_settings.body.json": combo_settings,
    "item_catalog.body.json": item_catalog,
    "item_performance.body.json": item_performance,
    "item_snapshot.body.json": item_snapshot,
    "item_traffic_sources.body.json": item_traffic_sources,
    "order_income.body.json": order_income,
    "order_lines.body.json": order_lines,
    "shop_health_daily.body.json": shop_health_daily,
    "shop_traffic.body.json": shop_traffic,
    "sku_performance.body.json": sku_performance,
    "traffic_overview.body.json": traffic_overview,
    "voucher_settings.body.json": voucher_settings,
    };
    expect(here).toEqual(bodies);
  });

  it("package.json and manifest.json are at least the backend's skip_readers gate version", () => {
    const [minMajor = 0, minMinor = 0, minPatch = 0] = minVersionParity.min_version;
    for (const [file, version] of [["package.json", pkg.version], ["manifest.json", manifest.version]] as const) {
      const [major = 0, minor = 0, patch = 0] = version.split(".").map(Number);
      const atLeast =
        major !== minMajor ? major > minMajor : minor !== minMinor ? minor > minMinor : patch >= minPatch;
      expect(atLeast, `${file} ${version} < ${minVersionParity.min_version.join(".")}`).toBe(true);
    }
  });
});
