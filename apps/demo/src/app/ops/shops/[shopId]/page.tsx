"use client";

import { useParams } from "next/navigation";

import { OpsGate } from "../../../../components/ops/ops-shell";
import { OpsShopSettings } from "../../../../components/ops/ops-shop-settings";
import { OpsTikTokAdsStatusLine } from "../../../../components/tiktok-ads-connect-button";

export default function OpsShopSettingsPage() {
  const { shopId } = useParams<{ shopId: string }>();
  return (
    <OpsGate>
      {(me) => (
        <>
          <OpsTikTokAdsStatusLine shopId={shopId} />
          <OpsShopSettings me={me} shopId={shopId} />
        </>
      )}
    </OpsGate>
  );
}
