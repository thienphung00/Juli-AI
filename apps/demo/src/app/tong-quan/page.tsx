import { SellerSandboxConnection } from "../../components/reviewer/sandbox-connection-card";
import { SellerShopeePage } from "../../components/shopee-analytics/hosts";

/** Tổng quan (ADR-120 d.2/d.3; TikTok shops share it, W3). A partner account on the sandbox also gets its connection card. */
export default function TongQuanPage() {
  return (
    <>
      <SellerSandboxConnection />
      <SellerShopeePage screen="tong-quan" />
    </>
  );
}
