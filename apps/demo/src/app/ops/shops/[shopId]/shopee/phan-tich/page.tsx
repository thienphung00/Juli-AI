"use client";

import { useParams } from "next/navigation";

import { OpsShopPlatform } from "../../../../../../components/ops/shopee/ops-shop-platform";
import { OpsGate } from "../../../../../../components/ops/ops-shell";
import { OpsShopeeAnalytics } from "../../../../../../components/ops/shopee/ops-shopee-analytics";

export default function OpsShopeeAnalyticsPage() {
  const { shopId } = useParams<{ shopId: string }>();
  return <OpsGate>{(me) => <OpsShopPlatform shopId={shopId}>{(platform) => <OpsShopeeAnalytics me={me} platform={platform} shopId={shopId} />}</OpsShopPlatform>}</OpsGate>;
}
