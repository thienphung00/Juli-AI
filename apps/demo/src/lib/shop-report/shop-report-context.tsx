"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { startBootCalls, settleBootShop } from "../cache/boot";
import { useShopCache } from "../cache/lifecycle";
import { fetchShopAnalysis } from "../shop-analysis/api-client";
import type { ShopAnalysisEnvelope } from "../shop-analysis/types";
import { probeShopPlatform } from "../shopee-analytics/platform";
import { tiktokLegacyScreens } from "../tiktok-screens";
import { readActiveShop, storeActiveShop } from "../shop-session";
import { fetchShops, type Shop } from "../shops-client";
import { ensureFreshSession } from "../auth-refresh";
import { readReviewerRecord } from "../reviewer/session";

/**
 * Who the app is showing, and that shop's latest ADR-108 report — resolved
 * ONCE by the app shell (AC-8.5) so the header ("Juli đang chạy · cập nhật
 * HH:MM") and Home read the same envelope instead of each fetching it.
 *
 * - No stored Supabase session → `anonymous`: the bundled synthetic sample
 *   (the invented cosmetics shop of `phan-tich/sample-data.ts`), loaded lazily so the layout chunk stays small; no
 *   request leaves the origin.
 * - Session but no saved acting shop → the first shop `GET /v1/shops` returns, saved (owner #104).
 * - Session and no shop at all → `no-shop`: Home, Phân tích and Quyết định
 *   show the same bundled sample under a "Kết nối shop ›" strip (P13).
 * - Session + shop → `GET /v1/demo/analysis` (default ranking) through the
 *   one authenticated client; 404 → `empty`, failure → `error` (never the
 *   sample standing in for the seller's shop).
 *
 * Phân tích (AC-8.6) reads it too; only its rankings are fetched per cell.
 */

export interface ActingShop {
  readonly id: string;
  readonly name: string;
}

export type ShopReportState =
  | { readonly status: "resolving" }
  | { readonly status: "anonymous"; readonly envelope: ShopAnalysisEnvelope | null }
  | {
      readonly status: "no-shop";
      readonly token: string;
      /** The bundled sample the no-shop pages show (P13); `null` until it has loaded. */
      readonly envelope?: ShopAnalysisEnvelope | null;
    }
  | { readonly status: "loading"; readonly token: string; readonly shop: ActingShop }
  | { readonly status: "empty"; readonly token: string; readonly shop: ActingShop }
  | { readonly status: "error"; readonly token: string; readonly shop: ActingShop }
  | {
      readonly status: "ready";
      readonly token: string;
      readonly shop: ActingShop;
      readonly envelope: ShopAnalysisEnvelope;
    };

export interface ShopReportContextValue {
  readonly state: ShopReportState;
  /** Re-run the signed-in fetch (after an error). No-op when anonymous. */
  readonly reload: () => void;
}

const ShopReportContext = createContext<ShopReportContextValue | null>(null);

/** The bundled sample (P13: the cosmetics shop Phân tích and Quyết định show) — built in memory, never fetched. */
async function loadSample(): Promise<ShopAnalysisEnvelope> {
  const { sampleEnvelope } = await import("../phan-tich/sample-data");
  return sampleEnvelope();
}

interface ShopReportProviderProps {
  readonly children: ReactNode;
  /** Injectable for tests; defaults to the real authenticated client. */
  readonly loadAnalysis?: typeof fetchShopAnalysis;
  /** Injectable for tests; defaults to the real `GET /v1/shops` client. */
  readonly loadShops?: (accessToken: string) => Promise<Shop[]>;
}

export function ShopReportProvider({
  children,
  loadAnalysis = fetchShopAnalysis,
  loadShops = fetchShops,
}: ShopReportProviderProps) {
  const [state, setState] = useState<ShopReportState>({ status: "resolving" });
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    // batch-8 (tb4): the data calls of the tab being opened start NOW, with the last-used shop id,
    // beside the session and shop checks below (not after them).
    startBootCalls();
    // Deferred like every other browser-storage read in this app, so the
    // server render and the first client render agree.
    const timer = window.setTimeout(async () => {
      // P64: an expired access token is refreshed before the first /v1 read.
      // A refresh that throws must not leave the shell "resolving" for good: it is treated as signed out.
      const session = await ensureFreshSession().catch(() => null);
      if (cancelled) return;
      if (!session) {
        setState({ status: "anonymous", envelope: null });
        loadSample()
          .then((envelope) => {
            if (!cancelled) setState({ status: "anonymous", envelope });
          })
          .catch(() => undefined);
        return;
      }
      const token = session.accessToken;
      // Owner #104: no saved shop is not "no shop": act as the first one the account has, as Kết nối shop does.
      let active = readActiveShop();
      // A partner reviewer's shops come from the reviewer door (GET /v1/reviewer/me), never this list.
      if (!active && readReviewerRecord() === null) {
        const first = (await loadShops(token).catch(() => null))?.[0];
        if (cancelled) return;
        if (first) {
          active = { id: first.id, name: first.shop_name };
          storeActiveShop(active);
        }
      }
      settleBootShop(active?.id ?? null);
      if (!active) {
        setState({ status: "no-shop", token, envelope: null });
        loadSample()
          .then((envelope) => {
            if (!cancelled) setState({ status: "no-shop", token, envelope });
          })
          .catch(() => undefined);
        return;
      }
      const shop: ActingShop = { id: active.id, name: active.name };
      setState({ status: "loading", token, shop });
      // Ask which marketplace this is BEFORE any TikTok-only read: a Shopee shop never calls
      // /v1/demo/analysis (it has no such report: "empty"). A TikTok shop reads it only while the ADR-108
      // screens are on (`tiktokLegacyScreens`); the shared Tổng quan / Phân tích need no report, so the
      // shell never waits for it (W3). An unknown platform is an error the shell offers to retry, never a guess.
      const legacy = tiktokLegacyScreens(new URLSearchParams(window.location.search));
      const read = async (): Promise<"unknown" | ShopAnalysisEnvelope | null> => {
        const platform = await probeShopPlatform(token, shop.id).catch(() => null);
        if (platform === null) return "unknown";
        if (platform === "shopee" || !legacy) return null;
        return loadAnalysis({ token, shopId: shop.id });
      };
      read()
        .then((result) => {
          if (cancelled) return;
          if (result === "unknown") {
            setState({ status: "error", token, shop });
            return;
          }
          setState(result ? { status: "ready", token, shop, envelope: result } : { status: "empty", token, shop });
        })
        .catch(() => {
          if (!cancelled) setState({ status: "error", token, shop });
        });
    }, 0);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [loadAnalysis, loadShops, reloadKey]);

  // batch-8 (tb4): the versions poll and the idle prefetch of the other tabs, for the acting shop.
  useShopCache("token" in state ? state.token : null, "shop" in state ? state.shop.id : null);
  const reload = useCallback(() => setReloadKey((key) => key + 1), []);
  const value = useMemo(() => ({ state, reload }), [state, reload]);

  return <ShopReportContext.Provider value={value}>{children}</ShopReportContext.Provider>;
}

export function useShopReport(): ShopReportContextValue {
  const value = useContext(ShopReportContext);
  if (!value) {
    throw new Error("useShopReport must be used inside ShopReportProvider (the app shell).");
  }
  return value;
}

/** Like {@link useShopReport}, `null` outside the provider (screens that also run without the shell). */
export function useShopReportOptional(): ShopReportContextValue | null {
  return useContext(ShopReportContext);
}

/** The envelope the header and Home show, whichever door the visitor used. */
export function envelopeOf(state: ShopReportState): ShopAnalysisEnvelope | null {
  if (state.status === "ready") return state.envelope;
  if (state.status === "anonymous") return state.envelope;
  return null;
}
