/**
 * `GET /v1/shops/me/sync-status` (P101 W2 B-5): the TikTok shop's backfill progress
 * (days out of 90) and the date its analytics run to. Bearer + `X-Shop-Id`, read-only. The request
 * and response types are the generated client's (`shared/api`, split Phase 2 Wave B).
 */

import { getJson, type components, type GetPath } from "../../shared/api";

export const SYNC_STATUS_API_PATH = "/v1/shops/me/sync-status" as const satisfies GetPath;

type SyncStatusResponse = components["schemas"]["SyncStatusResponse"];

/** The generated response; `state` names the values the line reads but stays open, as the API's. */
export type SyncStatus = Readonly<
  Omit<SyncStatusResponse, "state"> & {
    state: "disconnected" | "needs_reauth" | "backfilling" | "degraded" | "active" | string;
  }
>;

export class SyncStatusFetchError extends Error {
  constructor(public readonly status: number) {
    super(`Sync status fetch failed (${status})`);
    this.name = "SyncStatusFetchError";
  }
}

function isSyncStatus(value: unknown): value is SyncStatusResponse {
  if (!value || typeof value !== "object") return false;
  const body = value as Partial<SyncStatusResponse>;
  return (
    typeof body.backfilling === "boolean" &&
    typeof body.history_days_done === "number" &&
    typeof body.history_days_total === "number"
  );
}

export async function fetchSyncStatus(options: {
  readonly token: string;
  readonly shopId: string;
  readonly fetchImpl?: typeof fetch;
}): Promise<SyncStatus> {
  const result = await getJson(SYNC_STATUS_API_PATH, { ...options, isBody: isSyncStatus });
  if (!result.ok) throw new SyncStatusFetchError(result.status);
  return result.body;
}

/** The single status line, or null when there is nothing to say. */
export function syncStatusLine(status: SyncStatus): string | null {
  if (status.state === "backfilling" && status.backfilling) {
    return `Đang tải dữ liệu ${status.history_days_total} ngày · ${status.history_days_done}/${status.history_days_total}`;
  }
  if (status.state === "disconnected" || status.state === "needs_reauth") return null;
  const match = status.data_through ? /^\d{4}-(\d{2})-(\d{2})$/.exec(status.data_through) : null;
  return match ? `Số liệu đến ${match[2]}/${match[1]}` : null;
}
