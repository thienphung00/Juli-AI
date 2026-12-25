/**
 * SAPI-U1 (connect): the seller connects the active shop to Juli's three Shopee apps.
 *
 * - `GET /v1/auth/shopee/status` answers every app's state (all three always present, in order);
 *   the shapes below mirror `AppStatus` / `ShopeeStatus` in `backend/.../auth_shopee.py`.
 * - `GET /v1/auth/shopee/start?app=` answers `{authorize_url}`; the browser only navigates to it
 *   (a bearer token cannot ride a top-level navigation), as in `tiktok-ads-connect-client.ts`.
 */

export const SHOPEE_API_STATUS_PATH = "/v1/auth/shopee/status" as const;
export const SHOPEE_API_START_PATH = "/v1/auth/shopee/start" as const;

export type ShopeeApiApp = "erp" | "ads" | "ams";
export type ShopeeApiState = "connected" | "needs_reauth" | "revoked" | "not_connected";

export interface ShopeeApiAppStatus {
  app: ShopeeApiApp;
  label: string;
  required: boolean;
  configured: boolean;
  state: ShopeeApiState;
  /** Naive UTC ISO datetime, or null (known for `erp` only). */
  grant_expires_at: string | null;
  /** `now < end <= now + 7 days`. */
  expires_soon: boolean;
  /** an active grant whose end has passed. */
  expired: boolean;
  terms_pending: boolean;
}

export interface ShopeeApiStatus {
  environment: string;
  apps: ShopeeApiAppStatus[];
}

export class ShopeeApiConnectError extends Error {
  constructor(
    public readonly status: number,
    detail?: string,
  ) {
    super(detail ?? `Shopee API request failed (${status})`);
    this.name = "ShopeeApiConnectError";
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
    throw new ShopeeApiConnectError(response.status, detail);
  }
  return (await response.json()) as T;
}

export async function fetchShopeeApiStatus(
  accessToken: string,
  shopId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<ShopeeApiStatus> {
  const body = await getJson<ShopeeApiStatus>(SHOPEE_API_STATUS_PATH, accessToken, shopId, fetchImpl);
  // an answer without the app list is a failed read (the rows show a retry), never a crash
  if (!body || !Array.isArray(body.apps)) throw new ShopeeApiConnectError(200, "Unexpected status answer");
  return body;
}

export function startShopeeApiConnect(
  accessToken: string,
  shopId: string,
  app: ShopeeApiApp,
  fetchImpl: typeof fetch = fetch,
): Promise<{ authorize_url: string }> {
  return getJson(`${SHOPEE_API_START_PATH}?app=${encodeURIComponent(app)}`, accessToken, shopId, fetchImpl);
}

const VN_OFFSET_MS = 7 * 60 * 60 * 1000;

/**
 * `2027-06-01T17:00:00` (naive UTC, as the status route answers) → `02/06/2027`: the date in Vietnam
 * (Asia/Ho_Chi_Minh, +7), dd/mm/yyyy. A value with an explicit zone is honoured.
 */
export function formatGrantEnd(value: string | null): string | null {
  if (!value) return null;
  const zoned = /(Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
  const at = new Date(zoned);
  if (Number.isNaN(at.getTime())) return null;
  const vn = new Date(at.getTime() + VN_OFFSET_MS);
  const dd = String(vn.getUTCDate()).padStart(2, "0");
  const mm = String(vn.getUTCMonth() + 1).padStart(2, "0");
  return `${dd}/${mm}/${vn.getUTCFullYear()}`;
}
