"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";

import {
  deleteShopRule,
  fetchShopRules,
  putShopRule,
  type AuthedOptions,
} from "../../lib/quyet-dinh/api-client";
import { SAMPLE_SHOP, SAMPLE_TOKEN } from "../../lib/quyet-dinh/sample-data";
import type { ShopRules } from "../../lib/quyet-dinh/types";
import { reviewerRulesPlatform, type RulesPlatform } from "../../lib/quyet-dinh/off-api-rules";
import { DEMO_BUILDER_BASE, createBuilderApi } from "../../lib/shopee-decisions/builder-api";
import { isLivePinReviewer, isSampleShopReviewer, useReviewer } from "../../lib/reviewer/mode";
import { reviewerSampleClients, reviewerSampleEpoch, subscribeReviewerSample } from "../../lib/reviewer/sample-store";
import { probeShopPlatform } from "../../lib/shopee-analytics/platform";
import { readActiveShop } from "../../lib/shop-session";
import { readAuthSession } from "../../lib/supabase-auth";
import { AppPageHeader } from "../app-shell/page-header";
import { ConnectorSettings } from "../connector/connector-settings";
import { PRIVACY_TAB_LABEL, PrivacySettings } from "../privacy-settings";
import { SettingsView } from "../settings-view";
import { ShopeeApiConnect } from "../shopee-api-connect";
import { PLANNED_CHANGES_TAB_LABEL, PlannedChangesSettings } from "../planned-changes/planned-changes-settings";
import { ENGINE_WINDOW_TAB_LABEL, EngineWindowSettings } from "../engine-window/engine-window-settings";
import { EXCLUSIONS_TAB_LABEL, ExclusionsSettings } from "../exclusions/exclusions-settings";
import { SHOP_INPUTS_TAB_LABEL, ShopInputsSettings } from "../shop-inputs/shop-inputs-settings";
import { RulesEditor, type RulesEditorProps } from "./rules-editor";

/**
 * /settings (the avatar menu's Cài đặt). Signed in → the shop's rules editor
 * (ADR-109 d.12, the same component Quyết định's "Sửa" opens); anonymous →
 * the existing sign-in placeholder, no request. P32-E (D42 amendment 2): the
 * partner trial account in the sample shop edits the sample's rules in the
 * session's in-memory store ("Mô phỏng · không lưu"), the same rules
 * Quyết định's "Sửa" shows — no request. batch-1201 (#49): on a live pin the
 * partner account also has Quyền riêng tư, with the data download only.
 */
export function SettingsPageClient() {
  const reviewer = useReviewer();
  const [auth, setAuth] = useState<SettingsAuth | null | undefined>(undefined);
  const [tab, setTab] = useState<SettingsTab>("rules");
  // P96: the Juli Connector tab is Shopee-only (the extension reads Shopee Seller Centre).
  // The rules editor names the shop's marketplace, so it waits for the answer (null = not known yet).
  const [platform, setPlatform] = useState<RulesPlatform | null>(null);
  const shopee = platform === "shopee";
  useEffect(() => {
    if (!auth?.shop) return;
    let live = true;
    probeShopPlatform(auth.token, auth.shop.shopId)
      .then((p) => live && setPlatform(p === "shopee" || p === "tiktok" ? p : "unknown"))
      .catch(() => live && setPlatform("unknown"));
    return () => {
      live = false;
    };
  }, [auth]);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const session = readAuthSession();
      const shop = readActiveShop();
      setAuth(
        session
          ? { token: session.accessToken, shop: shop ? { shopId: shop.id, shopName: shop.name } : null }
          : null,
      );
      setTab(readSettingsTab(window.location.search));
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  if (reviewer?.sample) return <ReviewerSampleRulesSettings />;
  if (auth === undefined) return <p className="demo-kicker">Đang tải…</p>;
  if (auth === null) return <SettingsView />;
  // P50 (D68.6) / batch-1201 (#49, #177): a partner trial account has the rules and, on a live pin, the
  // data download; the sample shop also the seller's shop-data tabs. Never the Juli Connector, and
  // every other privacy right is the seller's own.
  if (reviewer) {
    if (!auth.shop) return <SettingsView />;
    if (platform === null) return <p className="demo-kicker">Đang tải…</p>;
    const download = isLivePinReviewer(reviewer);
    const shopData = isSampleShopReviewer(reviewer);
    const open = (download && (tab === "privacy" || tab === "engine")) || (shopData && isShopDataTab(tab));
    const shown: SettingsTab = open ? tab : "rules";
    const pick = (next: SettingsTab) => {
      setTab(next);
      writeSettingsTab(next);
    };
    const reviewerTabs = download ? <SettingsTabs active={shown} onChange={pick} showEngine showShopData={shopData} /> : undefined;
    if (shown === "engine") {
      return <EngineWindowSettings auth={{ token: auth.token, shopId: auth.shop.shopId }} shopName={auth.shop.shopName} tabs={reviewerTabs} />;
    }
    if (isShopDataTab(shown)) {
      return (
        <ShopDataSettings
          auth={{ token: auth.token, shopId: auth.shop.shopId }}
          shopName={auth.shop.shopName}
          tab={shown}
          tabs={reviewerTabs}
        />
      );
    }
    return shown === "privacy" ? (
      <PrivacySettings downloadShopId={auth.shop.shopId} tabs={reviewerTabs} token={auth.token} />
    ) : (
      <SignedInRulesSettings auth={{ token: auth.token, shopId: auth.shop.shopId }} platform={platform} shopName={auth.shop.shopName} tabs={reviewerTabs} />
    );
  }
  // Signed in without a shop yet: no rules to edit, but the account's privacy rights still apply.
  if (!auth.shop) return <PrivacySettings token={auth.token} />;
  if (platform === null) return <p className="demo-kicker">Đang tải…</p>;

  const choose = (next: SettingsTab) => {
    setTab(next);
    writeSettingsTab(next);
  };
  // owner #256: a TikTok shop has no Thông số shop / Loại trừ / Đề xuất kế hoạch (an old link shows the rules)
  // an unknown platform (the read failed) keeps the restricted set: it never falls back to the Shopee tabs
  const restricted = platform !== "shopee";
  const shown: SettingsTab = restricted && SHOPEE_DATA_TABS.includes(tab) ? "rules" : tab;
  const tabs = <SettingsTabs active={shown} onChange={choose} showConnector={shopee} showEngine showShopData={!restricted} />;
  if (shown === "connector" && shopee) {
    return (
      <ConnectorSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
    );
  }
  if (shown === "engine") {
    return (
      <EngineWindowSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
    );
  }
  if (shown === "inputs") {
    return (
      <ShopInputsSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
    );
  }
  if (shown === "exclusions") {
    return (
      <ExclusionsSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
    );
  }
  if (shown === "plan") {
    return (
      <PlannedChangesSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
    );
  }
  return shown === "privacy" ? (
    <PrivacySettings tabs={tabs} token={auth.token} />
  ) : (
    <>
      <SignedInRulesSettings
        auth={{ token: auth.token, shopId: auth.shop.shopId }}
        platform={platform}
        shopName={auth.shop.shopName}
        tabs={tabs}
      />
      {/* SAPI-U1: the Shopee shop's connection to Juli's three Shopee apps (never a TikTok or sample shop). */}
      {shopee && (
        <ShopeeApiConnect
          accessToken={auth.token}
          navigate={(url) => window.location.assign(url)}
          shopId={auth.shop.shopId}
        />
      )}
    </>
  );
}

interface SettingsAuth {
  readonly token: string;
  readonly shop: { readonly shopId: string; readonly shopName: string } | null;
}

export type SettingsTab = "rules" | "inputs" | "plan" | "privacy" | "exclusions" | "connector" | "engine";

/** The tabs that stand on Shopee data and routes: not on a TikTok shop (owner #256). */
const SHOPEE_DATA_TABS: readonly SettingsTab[] = ["inputs", "exclusions", "plan"];

/** `/settings?tab=quyen-rieng-tu` opens Quyền riêng tư (the /privacy page's "Cài đặt → Quyền riêng tư"). */
export const PRIVACY_TAB_QUERY = "quyen-rieng-tu";

/** `/settings?tab=thong-so-shop` opens Thông số shop (the seller's cost / stock / targets import). */
export const INPUTS_TAB_QUERY = "thong-so-shop";

/** `/settings?tab=de-xuat-ke-hoach` opens Đề xuất kế hoạch (the planned listing changes import, P91 D-13). */
export const PLAN_TAB_QUERY = "de-xuat-ke-hoach";

/** `/settings?tab=loai-tru-san-pham` opens Loại trừ sản phẩm (P92 B-1). */
export const EXCLUSIONS_TAB_QUERY = "loai-tru-san-pham";

/** `/settings?tab=cua-so-phan-tich` opens Cửa sổ phân tích (ETL-B7: the engine window, 7 / 30 / 90 ngày). */
export const ENGINE_TAB_QUERY = "cua-so-phan-tich";

/** `/settings?tab=juli-connector` opens Juli Connector (P96: the seller's pairing code; Shopee shops). */
export const CONNECTOR_TAB_QUERY = "juli-connector";

export function readSettingsTab(search: string): SettingsTab {
  const tab = new URLSearchParams(search).get("tab");
  if (tab === EXCLUSIONS_TAB_QUERY) return "exclusions";
  if (tab === ENGINE_TAB_QUERY) return "engine";
  if (tab === CONNECTOR_TAB_QUERY) return "connector";
  if (tab === PRIVACY_TAB_QUERY) return "privacy";
  if (tab === PLAN_TAB_QUERY) return "plan";
  return tab === INPUTS_TAB_QUERY ? "inputs" : "rules";
}

function writeSettingsTab(tab: SettingsTab): void {
  const url = new URL(window.location.href);
  if (tab === "privacy") url.searchParams.set("tab", PRIVACY_TAB_QUERY);
  else if (tab === "inputs") url.searchParams.set("tab", INPUTS_TAB_QUERY);
  else if (tab === "plan") url.searchParams.set("tab", PLAN_TAB_QUERY);
  else if (tab === "exclusions") url.searchParams.set("tab", EXCLUSIONS_TAB_QUERY);
  else if (tab === "engine") url.searchParams.set("tab", ENGINE_TAB_QUERY);
  else if (tab === "connector") url.searchParams.set("tab", CONNECTOR_TAB_QUERY);
  else url.searchParams.delete("tab");
  window.history.replaceState(window.history.state, "", url);
}

/** The signed-in settings tabs; pattern: `settings-view.tsx`. */
export function SettingsTabs({
  active,
  onChange,
  showConnector = false,
  showShopData = true,
  showEngine = false,
}: {
  readonly active: SettingsTab;
  readonly onChange: (tab: SettingsTab) => void;
  /** P96: a Shopee shop gets the Juli Connector tab. */
  readonly showConnector?: boolean;
  /** false (a TikTok shop): no Thông số shop, Loại trừ or Đề xuất kế hoạch tab. */
  readonly showShopData?: boolean;
  /** ETL-B7: the Cửa sổ phân tích tab, on both platforms and for a partner account too (R19). */
  readonly showEngine?: boolean;
}) {
  const tab = (key: SettingsTab, label: string) => (
    <button
      aria-selected={active === key}
      className="settings-view__tab"
      id={`settings-tab-${key}`}
      onClick={() => onChange(key)}
      role="tab"
      type="button"
    >
      {label}
    </button>
  );
  return (
    <div className="settings-tabs">
      <div aria-label="Phần cài đặt" className="settings-view__tabs" role="tablist">
        {tab("rules", "Quy tắc")}
        {showShopData ? tab("inputs", SHOP_INPUTS_TAB_LABEL) : null}
        {showShopData ? tab("exclusions", EXCLUSIONS_TAB_LABEL) : null}
        {showShopData ? tab("plan", PLANNED_CHANGES_TAB_LABEL) : null}
        {showEngine ? tab("engine", ENGINE_WINDOW_TAB_LABEL) : null}
        {showConnector ? tab("connector", "Juli Connector") : null}
        {tab("privacy", PRIVACY_TAB_LABEL)}
      </div>
    </div>
  );
}

/** The tabs over the shop's own data: Thông số shop, Loại trừ, Đề xuất kế hoạch. */
type ShopDataTab = "inputs" | "exclusions" | "plan";

function isShopDataTab(tab: SettingsTab): tab is ShopDataTab {
  return tab === "inputs" || tab === "exclusions" || tab === "plan";
}

/** One shop-data tab's page, as the sample-shop partner account opens it. */
function ShopDataSettings({
  tab,
  ...props
}: {
  readonly tab: ShopDataTab;
  readonly auth: { readonly token: string; readonly shopId: string };
  readonly shopName: string;
  readonly tabs?: ReactNode;
}) {
  if (tab === "inputs") return <ShopInputsSettings {...props} />;
  if (tab === "exclusions") return <ExclusionsSettings {...props} />;
  return <PlannedChangesSettings {...props} />;
}

const SAMPLE_AUTH: AuthedOptions = { token: SAMPLE_TOKEN, shopId: SAMPLE_SHOP.id };

function ReviewerSampleRulesSettings() {
  const reviewer = useReviewer();
  // the sample shop is the reviewer's own marketplace; when it is not stated the copy names neither
  const platform: RulesPlatform = reviewerRulesPlatform(reviewer?.platform);
  const epoch = useSyncExternalStore(subscribeReviewerSample, reviewerSampleEpoch, reviewerSampleEpoch);
  const store = reviewerSampleClients();
  const io = useMemo(() => {
    const fetchRules: typeof fetchShopRules = (options) => store.fetchRules(options);
    const putRule: typeof putShopRule = (options, ruleKey, value, setBy, scopeRef) =>
      store.putRule(options, ruleKey, value, setBy, scopeRef);
    const deleteRule: typeof deleteShopRule = (options, ruleKey, scopeRef) => store.deleteRule(options, ruleKey, scopeRef);
    return { fetchRules, putRule, deleteRule };
  }, [store]);
  return (
    <SignedInRulesSettings
      auth={SAMPLE_AUTH}
      deleteRule={io.deleteRule}
      fetchRules={io.fetchRules}
      key={epoch}
      platform={platform}
      readNames={false}
      putRule={io.putRule}
      shopName={SAMPLE_SHOP.name}
    />
  );
}

/**
 * A Shopee shop's cost rows are keyed `item_id` / `item_id:model_id`; the catalogue gives the product
 * (and variation) name to show instead. Empty while loading, on another platform, or when the read fails.
 */
function useScopeNames(platform: RulesPlatform, options: AuthedOptions, rules: ShopRules | "loading" | "error"): Readonly<Record<string, string>> {
  const [names, setNames] = useState<Readonly<Record<string, string>>>({});
  const refs = useMemo(() => {
    if (platform !== "shopee" || typeof rules === "string") return [] as string[];
    const all = [...Object.keys(rules.sku_cost ?? {}), ...Object.keys(rules.product_cost ?? {}), ...Object.keys(rules.max_discount_pct ?? {})];
    return [...new Set(all)].sort();
  }, [platform, rules]);
  const key = refs.join("|");
  useEffect(() => {
    if (refs.length === 0) return;
    let live = true;
    const api = createBuilderApi({ base: DEMO_BUILDER_BASE, token: options.token, shopId: options.shopId, fetchImpl: options.fetchImpl });
    const items = [...new Set(refs.map((r) => r.split(":")[0]!))];
    void (async () => {
      const out: Record<string, string> = {};
      for (const item of items) {
        try {
          const list = await api.variations(item);
          out[item] = list.name;
          for (const v of list.variations) out[`${item}:${v.variation_id}`] = v.name && v.name !== list.name ? `${list.name} · ${v.name}` : list.name;
        } catch {
          // unknown product: the row keeps its code
        }
      }
      if (live) setNames(out);
    })();
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` stands for `refs`; `options` is stable per shop
  }, [key, options.token, options.shopId]);
  return names;
}

export function SignedInRulesSettings({
  auth,
  shopName,
  fetchRules = fetchShopRules,
  putRule = putShopRule,
  deleteRule = deleteShopRule,
  tabs,
  platform,
  readNames = true,
}: {
  readonly auth: AuthedOptions;
  readonly platform: RulesPlatform;
  /** The sample shop has no catalogue to read: its cost rows keep their codes and nothing is requested. */
  readonly readNames?: boolean;
  readonly shopName: string;
  /** The settings tablist (signed-in sellers), under the page header. */
  readonly tabs?: ReactNode;
  readonly fetchRules?: typeof fetchShopRules;
  readonly putRule?: typeof putShopRule;
  readonly deleteRule?: typeof deleteShopRule;
}) {
  const options = useMemo(() => ({ token: auth.token, shopId: auth.shopId, fetchImpl: auth.fetchImpl }), [auth]);
  const [rules, setRules] = useState<ShopRules | "loading" | "error">("loading");
  const load = useCallback(
    () =>
      fetchRules(options)
        .then(setRules)
        .catch(() => setRules("error")),
    [fetchRules, options],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const names = useScopeNames(readNames ? platform : "unknown", options, rules);

  const onSave: RulesEditorProps["onSave"] = async (ruleKey, value, setBy, scopeRef) => {
    await putRule(options, ruleKey, value, setBy, scopeRef);
    await load();
  };
  const onDelete: RulesEditorProps["onDelete"] = async (ruleKey, scopeRef) => {
    await deleteRule(options, ruleKey, scopeRef);
    await load();
  };

  return (
    <section aria-labelledby="settings-title" className="qd-page">
      <AppPageHeader
        eyebrow="Cài đặt"
        lede={
          <>
            Quy tắc của <strong>{shopName}</strong>. Juli đọc các quy tắc này trước mỗi lượt chạy.{" "}
            <Link href="/decisions">Về Quyết định</Link>
          </>
        }
        title="Quy tắc do bạn đặt"
        titleId="settings-title"
      />
      {tabs}
      {rules === "loading" ? (
        <p role="status">Đang tải quy tắc…</p>
      ) : rules === "error" ? (
        <p className="qd-error" role="alert">
          Không tải được quy tắc của shop. Vui lòng thử lại.
        </p>
      ) : (
        <RulesEditor headingLevel={2} onDelete={onDelete} onSave={onSave} platform={platform} rules={rules} scopeNames={names} />
      )}
    </section>
  );
}
