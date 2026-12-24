"use client";

import { useEffect, useState } from "react";

import { readAuthSession } from "../../lib/supabase-auth";
import {
  type ShopeeApiAppStatus,
  type ShopeeApiStatus,
  fetchShopeeApiStatus,
  formatGrantEnd,
} from "../../lib/shopee-api-connect-client";
import { NavLink } from "./ui";

/**
 * SAPI-U1 (expiry notice, D639): one line per Shopee app whose grant ends within the next 7 days
 * (or has ended), soonest first, at the top of Thực hiện. Same shape as `TermStrip`: a pure function
 * returning `{tone, text}`, `role="status"`, class `demo-notice`. No caption, no badge.
 */
export const GRANT_SETTINGS_HREF = "/settings";
export const GRANT_RECONNECT_LABEL = "Kết nối lại ›";

export interface GrantNotice {
  readonly app: string;
  readonly tone: "soon" | "expired";
  readonly text: string;
}

/** The lines for a status answer; `[]` when nothing ends soon, nothing is connected, or there is no answer. */
export function grantNotices(status: ShopeeApiStatus | null | undefined): readonly GrantNotice[] {
  if (!status || !Array.isArray(status.apps)) return [];
  const rows: { row: ShopeeApiAppStatus; end: string; at: number; tone: GrantNotice["tone"] }[] = [];
  for (const row of status.apps) {
    if (row.state !== "connected" || !(row.expired || row.expires_soon)) continue;
    const end = formatGrantEnd(row.grant_expires_at);
    if (!end) continue;
    const at = Date.parse(/(Z|[+-]\d{2}:?\d{2})$/.test(row.grant_expires_at ?? "") ? (row.grant_expires_at as string) : `${row.grant_expires_at}Z`);
    rows.push({ row, end, at, tone: row.expired ? "expired" : "soon" });
  }
  rows.sort((a, b) => a.at - b.at);
  return rows.map(({ row, end, tone }) => ({
    app: row.app,
    tone,
    text: `Kết nối Shopee (${row.label}) ${tone === "expired" ? "đã hết hạn" : "hết hạn"} ngày ${end}.`,
  }));
}

export function GrantExpiryNoticeView({ status }: { readonly status: ShopeeApiStatus | null | undefined }) {
  const notices = grantNotices(status);
  if (notices.length === 0) return null;
  return (
    <>
      {notices.map((n) => (
        <p className="demo-notice" data-testid={`grant-notice-${n.app}`} data-tone={n.tone} key={n.app} role="status">
          {n.text} <NavLink href={GRANT_SETTINGS_HREF}>{GRANT_RECONNECT_LABEL}</NavLink>
        </p>
      ))}
    </>
  );
}

/** One status call per mount; a failed call, or no session, shows nothing (never blocks the tab). */
export function GrantExpiryNotice({
  shopId,
  load = fetchShopeeApiStatus,
}: {
  readonly shopId: string;
  readonly load?: (accessToken: string, shopId: string) => Promise<ShopeeApiStatus>;
}) {
  const [status, setStatus] = useState<ShopeeApiStatus | null>(null);
  useEffect(() => {
    const token = readAuthSession()?.accessToken;
    if (!token) return;
    let live = true;
    load(token, shopId)
      .then((next) => {
        if (live) setStatus(next);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [shopId, load]);
  return <GrantExpiryNoticeView status={status} />;
}
