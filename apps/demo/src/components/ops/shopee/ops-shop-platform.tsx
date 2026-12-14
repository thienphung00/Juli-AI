"use client";

import { useEffect, useState, type ReactNode } from "react";

import type { NavPlatform } from "../../../lib/app-navigation";
import { opsApi, type OpsApi } from "../../../lib/ops/api";
import { platformOf } from "../../../lib/shop-platform";
import { OpsSkeleton } from "../ops-skeleton";

/**
 * Learns which marketplace a shop is on (`shops.platform`, read from the shop's settings page) and hands it to
 * the Ops pages under `/ops/shops/<id>/shopee/*` (D397). Until it is known nothing page-specific is drawn, so a
 * TikTok shop never flashes Shopee words and no Shopee-only request is made for it.
 */
export function OpsShopPlatform({
  shopId,
  api = opsApi,
  children,
}: {
  readonly shopId: string;
  readonly api?: Pick<OpsApi, "settings">;
  readonly children: (platform: NavPlatform) => ReactNode;
}) {
  const [state, setState] = useState<{ readonly shopId: string; readonly platform: NavPlatform | "failed" } | null>(null);
  useEffect(() => {
    let live = true;
    api
      .settings(shopId)
      .then((page) => live && setState({ shopId, platform: platformOf(page.shop.platform) }))
      .catch(() => live && setState({ shopId, platform: "failed" }));
    return () => {
      live = false;
    };
  }, [api, shopId]);
  if (!state || state.shopId !== shopId) return <OpsSkeleton rows={3} variant="cards" />;
  if (state.platform === "failed") return <p role="alert">Không tải được thông tin shop.</p>;
  return <>{children(state.platform)}</>;
}
