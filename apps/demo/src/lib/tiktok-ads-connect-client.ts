/**
 * R0-tiktok-ads: connecting the shop's TikTok ad account (Business API advertiser OAuth).
 *
 * - `GET /v1/auth/tiktok/business/start` answers the TikTok authorize URL with a signed
 *   state that names the seller and the active shop (`X-Shop-Id`); the browser only
 *   navigates to it, as in `tiktok-connect-client.ts` (a bearer token cannot ride a
 *   top-level navigation).
 * - `GET /v1/tiktok-ads/status` answers the shop's connection status and the newest
 *   day the daily job stored.
 *
 * Path constants are named after what they do, never in the vendor's screaming-snake
 * shape (`tests/unit/test_issue_397_demo_workspace_contract.py`).
 */

export const ADS_CONNECT_START_PATH = "/v1/auth/tiktok/business/start" as const;
export const ADS_STATUS_PATH = "/v1/tiktok-ads/status" as const;

/**
 * `needs_reauth`: TikTok rejected the grant's token (owner Q153); the seller connects again.
 * `not_tiktok`: a Shopee shop; nothing TikTok is shown on it (D399).
 */
export type AdsConnectionStatus = "connected" | "not_connected" | "needs_reauth" | "error" | "not_tiktok";

export interface AdsStatus {
  status: AdsConnectionStatus;
  advertiser_count: number;
  /** ISO date (YYYY-MM-DD) of the newest stored day, or null. */
  last_sync_day: string | null;
  connected_at: string | null;
}

export class AdsConnectError extends Error {
  constructor(
    public readonly status: number,
    detail?: string,
  ) {
    super(detail ?? `TikTok ads request failed (${status})`);
    this.name = "AdsConnectError";
  }
}

async function getJson<T>(path: string, accessToken: string, shopId: string, fetchImpl: typeof fetch): Promise<T> {
  const response = await fetchImpl(path, {
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${accessToken}`,
      "X-Shop-Id": shopId,
    },
    cache: "no-store",
  });
  if (!response.ok) {
    let detail: string | undefined;
    try {
      detail = ((await response.json()) as { detail?: string }).detail;
    } catch {
      detail = undefined;
    }
    throw new AdsConnectError(response.status, detail);
  }
  return (await response.json()) as T;
}

export function startAdsConnect(
  accessToken: string,
  shopId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<{ authorize_url: string }> {
  return getJson(ADS_CONNECT_START_PATH, accessToken, shopId, fetchImpl);
}

export function fetchAdsStatus(accessToken: string, shopId: string, fetchImpl: typeof fetch = fetch): Promise<AdsStatus> {
  return getJson(ADS_STATUS_PATH, accessToken, shopId, fetchImpl);
}

/** `2026-12-14` → `14/12/2026` (dd/mm/yyyy, no timezone shift: the day is a calendar day). */
export function formatSyncDay(day: string | null): string | null {
  if (!day) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(day);
  return match ? `${match[3]}/${match[2]}/${match[1]}` : null;
}
