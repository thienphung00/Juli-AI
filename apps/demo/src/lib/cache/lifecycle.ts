"use client";

import { useEffect } from "react";

import { probeShopPlatform } from "../shopee-analytics/platform";
import { readAuthSession } from "../supabase-auth";
import { scheduleIdlePrefetch, sellerApis, warmTabs, type Tab } from "./prefetch";
import { createVersionsFetcher, startVersionsPoll } from "./versions";

/**
 * What the app shell runs for the acting shop while a person is signed in (batch-8, tb4): the
 * versions poll and the idle prefetch of the other tabs. Both stop when the shop or the session
 * changes. Shopee shops prefetch all four tabs; a TikTok shop only the two shared analytics tabs.
 */
export function useShopCache(token: string | null, shopId: string | null): void {
  useEffect(() => {
    if (!token || !shopId) return;
    let live = true;
    let stop: (() => void) | null = null;
    // Nothing is asked before the marketplace is known (the shell's `shops/me` answer, shared, not repeated).
    void probeShopPlatform(token, shopId).then((platform) => {
      if (!live || !platform) return;
      const stopPoll = startVersionsPoll(createVersionsFetcher({ token, shopId, freshToken: () => readAuthSession()?.accessToken ?? null }));
      const cancelIdle = scheduleIdlePrefetch(() => {
        const tabs: readonly Tab[] = platform === "shopee" ? ["tong-quan", "phan-tich", "quyet-dinh", "du-lieu-shop"] : ["tong-quan", "phan-tich"];
        warmTabs(tabs, sellerApis({ token: readAuthSession()?.accessToken ?? token, shopId }));
      });
      stop = () => {
        stopPoll();
        cancelIdle();
      };
    });
    return () => {
      live = false;
      stop?.();
    };
  }, [token, shopId]);
}
