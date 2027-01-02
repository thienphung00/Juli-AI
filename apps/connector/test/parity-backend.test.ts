import { describe, expect, it } from "vitest";

import manifest from "../public/manifest.json";
import pkg from "../package.json";
import { POST_EMPTY_DATASETS, READER_DATASETS } from "../src/platforms/shopee/config";
import { ITEM_PERFORMANCE_ALIASES } from "../src/platforms/shopee/map";
import bodies from "../../../contracts/parity/connector_contract_bodies.json";
import minVersionParity from "../../../contracts/parity/connector_min_version.json";
import itemAliases from "../../../contracts/parity/connector_item_aliases.json";
import orderTypes from "../../../contracts/parity/connector_order_types.json";
import readerDatasets from "../../../contracts/parity/connector_reader_datasets.json";
import postEmpty from "../../../contracts/parity/connector_post_empty.json";
import connectorDatasets from "../../../contracts/parity/connector_datasets.json";
import ads_keyword_settings from "./fixtures/contract/ads_keyword_settings.body.json";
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
import scAdvisor from "../../../contracts/parity/connector_sc_advisor.json";
import sca_competing_products_1 from "./fixtures/readers/sc_advisor/competing_products_1.json";
import sca_competing_products_5 from "./fixtures/readers/sc_advisor/competing_products_5.json";
import sca_competing_products_empty from "./fixtures/readers/sc_advisor/competing_products_empty.json";
import sca_competing_requests from "./fixtures/readers/sc_advisor/competing_requests.json";
import sca_refused_handbuilt from "./fixtures/readers/sc_advisor/refused.handbuilt.json";
import sca_top_keywords_3x30 from "./fixtures/readers/sc_advisor/top_keywords_3x30.json";

// `contracts/parity/*.json` is emitted by the backend producers in scripts/contracts/producers
// (split Phase 2): the backend owns these values, the Connector must match them.

describe("Connector parity with the backend (contracts/parity)", () => {
  it("READER_DATASETS equals the backend's reader dataset map", () => {
    expect(Object.keys(readerDatasets).length).toBeGreaterThan(0);
    expect(JSON.parse(JSON.stringify(READER_DATASETS))).toEqual(readerDatasets);
  });

  it("POST_EMPTY_DATASETS equals the backend's list (the freshness alert judges them by post age)", () => {
    expect(postEmpty.length).toBeGreaterThan(0);
    expect([...POST_EMPTY_DATASETS].sort()).toEqual(postEmpty);
  });

  it("every dataset the Connector posts is the backend's expected list, both ways (freshness alert)", () => {
    // The dataset names exist only as type unions (MydataDataset | ReaderDataset), so they are read
    // from the source. flash_sale is read on its own page but posted as promotion_daily rows.
    const source = Object.values(
      import.meta.glob("../src/platforms/shopee/config.ts", { query: "?raw", import: "default", eager: true }),
    )[0] as string;
    // comments first: a doc comment may hold ";" or a quoted name
    const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/[^\n]*/g, "");
    const union = (name: string): string[] => {
      const body = new RegExp(`export type ${name} =([^;]*);`).exec(code)?.[1] ?? "";
      return [...body.matchAll(/"([a-z0-9_]+)"/g)].map((m) => m[1] as string);
    };
    const declared = new Set([...union("MydataDataset"), ...union("ReaderDataset")]);
    declared.delete("flash_sale");
    expect(declared.size).toBeGreaterThan(30);
    expect([...declared].sort()).toEqual(Object.keys(connectorDatasets).sort());
  });

  it("the item-performance alias list equals the backend's (R0.C3)", () => {
    expect(Object.keys(itemAliases).length).toBe(5);
    expect(ITEM_PERFORMANCE_ALIASES).toEqual(itemAliases);
  });

  it("the new R0 datasets are gated at the backend's floor, never below the package version", () => {
    const [minor = 0, patch = 0] = pkg.version.split(".").slice(1).map(Number);
    for (const dataset of ["sku_performance", "ads_keyword_daily", "ads_keyword_settings", "ads_hourly"] as const) {
      const [, floorMinor = 0, floorPatch = 0] = minVersionParity.dataset_floors[dataset];
      expect(minor > floorMinor || (minor === floorMinor && patch >= floorPatch), dataset).toBe(true);
    }
  });

  it("the contract fixture bodies equal the backend's copies", () => {
    const here = {
    "ads_campaign_daily.body.json": ads_campaign_daily,
    "ads_keyword_daily.body.json": ads_keyword_daily,
    "ads_keyword_settings.body.json": ads_keyword_settings,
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

  it("the SCA-P0 Seller Centre advisor reader fixtures equal the backend's copies", () => {
    const here = {
      "competing_products_1.json": sca_competing_products_1,
      "competing_products_5.json": sca_competing_products_5,
      "competing_products_empty.json": sca_competing_products_empty,
      "competing_requests.json": sca_competing_requests,
      "refused.handbuilt.json": sca_refused_handbuilt,
      "top_keywords_3x30.json": sca_top_keywords_3x30,
    };
    expect(Object.keys(scAdvisor).length).toBe(6);
    expect(here).toEqual(scAdvisor);
  });

  it("a dataset the backend gives no order type is posted with order_type null (D485)", () => {
    // `orderTypes` is {dataset: has_order_type} read from the backend's DatasetSpecs; the bodies
    // are the mapper outputs pinned in contract.test.ts. A fixture-less dataset is not covered.
    const without = Object.entries(orderTypes).filter(([, has]) => !has).map(([dataset]) => dataset);
    expect(without.length).toBeGreaterThan(10);
    const checked: string[] = [];
    for (const [file, body] of Object.entries(bodies)) {
      const dataset = file.replace(/\.body\.json$/, "");
      expect(dataset in orderTypes, `${dataset} is a backend dataset`).toBe(true);
      if (!(orderTypes as Record<string, boolean>)[dataset]) {
        expect((body as { order_type: unknown }).order_type, dataset).toBeNull();
        checked.push(dataset);
      }
    }
    expect(checked).toContain("ads_keyword_settings");
  });

  it("the Seller Centre advisor datasets (SCA-C1) are gated at 0.3.53, the release that shipped them (0.3.54 moves no floor)", () => {
    const floors = minVersionParity.dataset_floors as Record<string, number[]>;
    expect(floors.sc_top_keywords?.join(".")).toBe("0.3.53");
    expect(floors.sc_competing_products?.join(".")).toBe("0.3.53");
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
