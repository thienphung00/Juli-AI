"use client";

import { useEffect, useState } from "react";

import { opsRequest } from "../lib/ops/api";
import {
  type AdsStatus,
  fetchAdsStatus,
  formatSyncDay,
  startAdsConnect,
} from "../lib/tiktok-ads-connect-client";

export const ADS_CONNECT_LABEL = "Kết nối quảng cáo TikTok";
export const ADS_RECONNECT_LABEL = "Kết nối lại";
export const ADS_CONNECTED_LABEL = "Đã kết nối quảng cáo TikTok";
export const ADS_FAILED_COPY = "Chưa kết nối được. Vui lòng thử lại.";

/**
 * R0-tiktok-ads: the seller connects the active shop's TikTok ad account. Connected shows
 * "Đã kết nối" plus the newest synced day (dd/mm/yyyy); a grant in error or rejected by TikTok
 * (needs_reauth) shows "Kết nối lại".
 * No caption (owner rule: no explanations on screens).
 */
export function TikTokAdsConnectButton({
  accessToken,
  shopId,
  navigate,
  loadStatus = fetchAdsStatus,
  startConnect = startAdsConnect,
}: {
  accessToken: string;
  shopId: string;
  navigate: (url: string) => void;
  loadStatus?: (accessToken: string, shopId: string) => Promise<AdsStatus>;
  startConnect?: (accessToken: string, shopId: string) => Promise<{ authorize_url: string }>;
}) {
  const [status, setStatus] = useState<AdsStatus | null>(null);
  const [phase, setPhase] = useState<"idle" | "starting" | "error">("idle");

  useEffect(() => {
    let live = true;
    loadStatus(accessToken, shopId)
      .then((next) => {
        if (live) setStatus(next);
      })
      .catch(() => {
        if (live) setStatus(null);
      });
    return () => {
      live = false;
    };
  }, [accessToken, shopId, loadStatus]);

  const begin = async () => {
    setPhase("starting");
    try {
      const { authorize_url } = await startConnect(accessToken, shopId);
      navigate(authorize_url);
    } catch {
      setPhase("error");
    }
  };

  if (status?.status === "connected") {
    const day = formatSyncDay(status.last_sync_day);
    return (
      <p className="connect-shop__ads" data-testid="tiktok-ads-connected">
        {ADS_CONNECTED_LABEL}
        {day ? ` · ${day}` : ""}
      </p>
    );
  }

  return (
    <>
      <button
        className="juli-btn juli-btn--secondary juli-btn--default"
        data-testid="tiktok-ads-connect-cta"
        disabled={phase === "starting"}
        onClick={begin}
        type="button"
      >
        {status?.status === "error" || status?.status === "needs_reauth"
          ? ADS_RECONNECT_LABEL
          : ADS_CONNECT_LABEL}
      </button>
      {phase === "error" && (
        <p aria-live="assertive" className="connect-shop__error" role="alert">
          {ADS_FAILED_COPY}
        </p>
      )}
    </>
  );
}

const OPS_STATUS_TEXT: Readonly<Record<Exclude<AdsStatus["status"], "not_tiktok">, string>> = {
  connected: "Đã kết nối",
  not_connected: "Chưa kết nối",
  needs_reauth: "Cần kết nối lại",
  error: "Lỗi kết nối",
};

/** Module scope so the effect below sees one stable function across renders. */
export function fetchOpsAdsStatus(shopId: string): Promise<AdsStatus> {
  return opsRequest<AdsStatus>(`/shops/${encodeURIComponent(shopId)}/tiktok-ads`);
}

/**
 * R0-tiktok-ads: the Ops shop page's read-only line (no action): the TikTok ads grant status
 * and the newest synced day. `GET /v1/ops/shops/{id}/tiktok-ads` (Xem+).
 */
export function OpsTikTokAdsStatusLine({
  shopId,
  loadStatus = fetchOpsAdsStatus,
}: {
  shopId: string;
  loadStatus?: (shopId: string) => Promise<AdsStatus>;
}) {
  const [status, setStatus] = useState<AdsStatus | null | "failed">(null);

  useEffect(() => {
    let live = true;
    loadStatus(shopId)
      .then((next) => {
        if (live) setStatus(next);
      })
      .catch(() => {
        if (live) setStatus("failed");
      });
    return () => {
      live = false;
    };
  }, [shopId, loadStatus]);

  if (status === null) return null;
  const kind = status === "failed" ? "error" : status.status;
  // D399: a Shopee shop shows no TikTok name, so no line at all
  if (kind === "not_tiktok") return null;
  const text = OPS_STATUS_TEXT[kind];
  const day = status === "failed" ? null : formatSyncDay(status.last_sync_day);
  return (
    <p data-testid="ops-tiktok-ads-status" style={{ fontSize: 13, margin: "8px 0" }}>
      Quảng cáo TikTok: {text}
      {day ? ` · Đồng bộ gần nhất ${day}` : ""}
    </p>
  );
}
