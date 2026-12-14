"use client";

import { useParams } from "next/navigation";

import { OpsShopPlatform } from "../../../../../../components/ops/shopee/ops-shop-platform";
import { OpsGate } from "../../../../../../components/ops/ops-shell";
import { OpsShopeeOrders } from "../../../../../../components/ops/shopee/ops-shopee-orders";

export default function OpsShopeeOrdersPage() {
  const { shopId } = useParams<{ shopId: string }>();
  return <OpsGate>{(me) => <OpsShopPlatform shopId={shopId}>{(platform) => <OpsShopeeOrders me={me} platform={platform} shopId={shopId} />}</OpsShopPlatform>}</OpsGate>;
}
