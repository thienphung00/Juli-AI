"use client";

import { useCallback, useEffect, useState } from "react";

import {
  type ShopeeApiApp,
  type ShopeeApiAppStatus,
  type ShopeeApiStatus,
  fetchShopeeApiStatus,
  formatGrantEnd,
  startShopeeApiConnect,
} from "../lib/shopee-api-connect-client";

export const SHOPEE_API_CONNECT_LABEL = "Kết nối";
export const SHOPEE_API_RECONNECT_LABEL = "Kết nối lại";
export const SHOPEE_API_RETRY_LABEL = "Thử lại";
export const SHOPEE_API_FAILED_COPY = "Chưa kết nối được. Vui lòng thử lại.";
export const SHOPEE_API_STATUS_FAILED_COPY = "Chưa tải được trạng thái kết nối.";
export const SHOPEE_API_EXPIRES_SOON_BADGE = "Sắp hết hạn";
export const SHOPEE_API_EXPIRED_BADGE = "Đã hết hạn";
export const SHOPEE_API_CONNECTED_TEXT = "Đã kết nối";
export const SHOPEE_API_ENDS_PREFIX = "Đến";
/** Seller Centre › Kênh Marketing › Tiếp thị liên kết (the AMS terms are accepted there). */
export const AMS_TERMS_STEP = "Chấp nhận điều khoản tại Kênh Marketing › Tiếp thị liên kết";
export const AMS_TERMS_LINK_LABEL = "Mở Seller Centre";
export const AMS_TERMS_URL = "https://banhang.shopee.vn/portal/marketing/affiliate";

/**
 * SAPI-U1 (connect): one row per Juli Shopee app, on Cài đặt of a Shopee shop. The label comes from the
 * status response (one home for the copy). No caption (owner rule: no explanations on screens).
 */
export function ShopeeApiConnect({
  accessToken,
  shopId,
  navigate,
  loadStatus = fetchShopeeApiStatus,
  startConnect = startShopeeApiConnect,
}: {
  accessToken: string;
  shopId: string;
  navigate: (url: string) => void;
  loadStatus?: (accessToken: string, shopId: string) => Promise<ShopeeApiStatus>;
  startConnect?: (accessToken: string, shopId: string, app: ShopeeApiApp) => Promise<{ authorize_url: string }>;
}) {
  const [status, setStatus] = useState<ShopeeApiStatus | "loading" | "failed">("loading");
  const [attempt, setAttempt] = useState(0);
  const [starting, setStarting] = useState<ShopeeApiApp | null>(null);
  const [failedApp, setFailedApp] = useState<ShopeeApiApp | null>(null);

  useEffect(() => {
    let live = true;
    loadStatus(accessToken, shopId)
      .then((next) => {
        if (live) setStatus(next);
      })
      .catch(() => {
        if (live) setStatus("failed");
      });
    return () => {
      live = false;
    };
  }, [accessToken, shopId, loadStatus, attempt]);

  const retry = useCallback(() => {
    setStatus("loading");
    setAttempt((n) => n + 1);
  }, []);

  const begin = async (app: ShopeeApiApp) => {
    setStarting(app);
    setFailedApp(null);
    try {
      const { authorize_url } = await startConnect(accessToken, shopId, app);
      navigate(authorize_url);
    } catch {
      setFailedApp(app);
      setStarting(null);
    }
  };

  if (status === "loading") return null;
  if (status === "failed") {
    return (
      <div className="shopee-api-connect" data-testid="shopee-api-connect">
        <p role="alert">{SHOPEE_API_STATUS_FAILED_COPY}</p>
        <button
          className="juli-btn juli-btn--secondary juli-btn--default"
          data-testid="shopee-api-retry"
          onClick={retry}
          type="button"
        >
          {SHOPEE_API_RETRY_LABEL}
        </button>
      </div>
    );
  }

  return (
    <div className="shopee-api-connect" data-testid="shopee-api-connect">
      {status.apps.map((row) => (
        <ShopeeApiRow
          environment={status.environment}
          failed={failedApp === row.app}
          key={row.app}
          onConnect={() => begin(row.app)}
          row={row}
          starting={starting === row.app}
        />
      ))}
    </div>
  );
}

function ShopeeApiRow({
  row,
  environment,
  starting,
  failed,
  onConnect,
}: {
  row: ShopeeApiAppStatus;
  environment: string;
  starting: boolean;
  failed: boolean;
  onConnect: () => void;
}) {
  const end = formatGrantEnd(row.grant_expires_at);
  const reconnect = row.state === "needs_reauth" || row.state === "revoked";
  return (
    <div className="shopee-api-connect__row" data-testid={`shopee-api-row-${row.app}`}>
      <span className="shopee-api-connect__label">{row.label}</span>
      {row.state === "connected" ? (
        <span className="shopee-api-connect__state" data-testid={`shopee-api-state-${row.app}`}>
          {SHOPEE_API_CONNECTED_TEXT}
          {end ? ` · ${SHOPEE_API_ENDS_PREFIX} ${end}` : ""}
          {row.expired ? (
            <span className="shopee-api-connect__badge" data-testid={`shopee-api-expired-${row.app}`} role="status">
              {SHOPEE_API_EXPIRED_BADGE}
            </span>
          ) : (
            row.expires_soon && (
              <span className="shopee-api-connect__badge" data-testid={`shopee-api-soon-${row.app}`} role="status">
                {SHOPEE_API_EXPIRES_SOON_BADGE}
              </span>
            )
          )}
        </span>
      ) : (
        <button
          className="juli-btn juli-btn--secondary juli-btn--default"
          data-testid={`shopee-api-cta-${row.app}`}
          disabled={starting || !row.configured}
          onClick={onConnect}
          type="button"
        >
          {reconnect ? SHOPEE_API_RECONNECT_LABEL : SHOPEE_API_CONNECT_LABEL}
        </button>
      )}
      {row.app === "ams" && row.terms_pending && (
        <p data-testid="shopee-api-ams-terms">
          {AMS_TERMS_STEP}
          {environment === "live" && (
            <>
              {" "}
              <a href={AMS_TERMS_URL} rel="noopener noreferrer" target="_blank">
                {AMS_TERMS_LINK_LABEL}
              </a>
            </>
          )}
        </p>
      )}
      {failed && (
        <p aria-live="assertive" role="alert">
          {SHOPEE_API_FAILED_COPY}
        </p>
      )}
    </div>
  );
}
