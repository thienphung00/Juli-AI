"use client";

import { useParams } from "next/navigation";

import { OpsShopPlatform } from "../../../../../../components/ops/shopee/ops-shop-platform";
import { OpsGate } from "../../../../../../components/ops/ops-shell";
import { OpsShopeeProducts } from "../../../../../../components/ops/shopee/ops-shopee-products";

export default function OpsShopeeProductsPage() {
  const { shopId } = useParams<{ shopId: string }>();
  return <OpsGate>{(me) => <OpsShopPlatform shopId={shopId}>{(platform) => <OpsShopeeProducts me={me} platform={platform} shopId={shopId} />}</OpsShopPlatform>}</OpsGate>;
}
