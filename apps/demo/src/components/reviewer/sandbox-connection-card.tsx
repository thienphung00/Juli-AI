"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  SANDBOX_CONNECTED_LABEL,
  SANDBOX_NEEDS_REAUTH_LABEL,
  SANDBOX_CONNECTION_TITLE,
  SANDBOX_LOAD_ERROR,
  SANDBOX_SYNC_ERROR,
  SANDBOX_SYNC_LABEL,
  SANDBOX_SYNCING,
  SANDBOX_SYNC_UNAVAILABLE,
} from "../../lib/reviewer/copy";
import { useGuideMark } from "../../lib/reviewer/guide-context";
import { useSandboxReviewer } from "../../lib/reviewer/mode";
import { useShopReportOptional } from "../../lib/shop-report/shop-report-context";
import { parseServerIso } from "../../lib/vn-format";
import { fetchSandboxShop, syncSandboxShop, type SandboxShop, type SyncResult } from "../../lib/reviewer/sandbox-client";

/**
 * P64 (D73): the partner reviewer's TikTok connection card — the live sandbox
 * shop, "Đã kết nối", when it was authorised, the scopes, when its data last
 * synced, and "Đồng bộ ngay". The sync is rate limited by the API (one per
 * 60 s): a 429 disables the button with a countdown. Shown only when
 * `mode == "sandbox"`: on Tổng quan, and on the older Trang chủ (`?adr108=1`).
 */

const TIME_ZONE = "Asia/Ho_Chi_Minh";
/** The API queues a poll; the card re-reads the shop every few seconds until the sync time changes. */
export const SYNC_REFRESH_MS = 5_000;
/** Stop re-reading after this long (the sync may have changed nothing, or failed quietly). */
export const SYNC_POLL_MAX_MS = 90_000;

export function absoluteVn(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const date = new Date(parseServerIso(iso));
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleString("vi-VN", {
    timeZone: TIME_ZONE,
    hour: "2-digit",
    minute: "2-digit",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
}

export function relativeVn(iso: string | null | undefined, nowMs: number): string | null {
  if (!iso) return null;
  const then = parseServerIso(iso);
  if (Number.isNaN(then)) return null;
  const seconds = Math.max(0, Math.round((nowMs - then) / 1000));
  if (seconds < 60) return "vừa xong";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} phút trước`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} giờ trước`;
  return `${Math.round(hours / 24)} ngày trước`;
}

type Load = { status: "loading" } | { status: "error" } | { status: "ready"; shop: SandboxShop };
type Notice = "syncing" | "unavailable" | "error" | null;

export interface SandboxConnectionCardProps {
  readonly token: string;
  readonly shopId?: string;
  /** Test seams. */
  readonly fetchShop?: () => Promise<SandboxShop>;
  readonly sync?: () => Promise<SyncResult>;
  readonly refreshMs?: number;
  readonly maxPollMs?: number;
}

export function SandboxConnectionCard({
  token,
  shopId,
  fetchShop = () => fetchSandboxShop({ token, shopId }),
  sync = () => syncSandboxShop({ token, shopId }),
  refreshMs = SYNC_REFRESH_MS,
  maxPollMs = SYNC_POLL_MAX_MS,
}: SandboxConnectionCardProps) {
  const markGuide = useGuideMark();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [notice, setNotice] = useState<Notice>(null);
  const [busy, setBusy] = useState(false);
  const [countdown, setCountdown] = useState(0);
  const [now, setNow] = useState(() => Date.now());
  const fetchRef = useRef(fetchShop);
  useEffect(() => {
    fetchRef.current = fetchShop;
  });
  const pollTimer = useRef<number | null>(null);
  const loadRef = useRef<Load>(load);
  useEffect(() => {
    loadRef.current = load;
  });

  const read = useCallback(() => {
    fetchRef.current().then(
      (shop) => setLoad({ status: "ready", shop }),
      () => setLoad((current) => (current.status === "ready" ? current : { status: "error" })),
    );
  }, []);

  const stopPolling = useCallback(() => {
    if (pollTimer.current !== null) window.clearTimeout(pollTimer.current);
    pollTimer.current = null;
  }, []);

  /** Re-read the shop every `refreshMs` until its sync time differs from `baseline` (or `maxPollMs` passes). */
  const pollUntilChanged = useCallback(
    (baseline: string | null) => {
      stopPolling();
      const deadline = Date.now() + maxPollMs;
      const tick = () => {
        fetchRef.current().then(
          (shop) => {
            setLoad({ status: "ready", shop });
            if (shop.synced_at !== baseline) {
              setNotice(null);
              pollTimer.current = null;
            } else if (Date.now() >= deadline) {
              setNotice(null);
              pollTimer.current = null;
            } else {
              pollTimer.current = window.setTimeout(tick, refreshMs);
            }
          },
          () => {
            if (Date.now() >= deadline) {
              setNotice(null);
              pollTimer.current = null;
            } else {
              pollTimer.current = window.setTimeout(tick, refreshMs);
            }
          },
        );
      };
      pollTimer.current = window.setTimeout(tick, refreshMs);
    },
    [maxPollMs, refreshMs, stopPolling],
  );

  useEffect(() => {
    const timer = window.setTimeout(read, 0);
    return () => window.clearTimeout(timer);
  }, [read]);

  useEffect(() => stopPolling, [stopPolling]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNow(Date.now());
      setCountdown((value) => (value > 0 ? value - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  const onSync = () => {
    markGuide("sync"); // P77: the reviewer pressed "Đồng bộ ngay"
    setBusy(true);
    setNotice(null);
    sync().then((result) => {
      setBusy(false);
      if (result.status === "queued") {
        const current = loadRef.current;
        setNotice("syncing");
        setCountdown(result.retryAfterSeconds);
        pollUntilChanged(current.status === "ready" ? current.shop.synced_at : result.syncedAt);
      } else if (result.status === "rate_limited") {
        setCountdown(result.retryAfterSeconds);
      } else {
        setNotice(result.status === "unavailable" ? "unavailable" : "error");
      }
    });
  };

  if (load.status !== "ready") {
    return (
      <div className="card sandbox-connection" data-testid="sandbox-connection">
        <p className="eyebrow">{SANDBOX_CONNECTION_TITLE}</p>
        {load.status === "error" ? (
          <p className="qv-inline-error" role="alert">
            {SANDBOX_LOAD_ERROR}
          </p>
        ) : (
          <p className="text-muted" role="status">
            Đang tải…
          </p>
        )}
      </div>
    );
  }

  const { shop, connection, synced_at: syncedAt } = load.shop;
  const connected = connection.status === "active" || connection.status === "connected";
  const authorised = absoluteVn(connection.authorized_at);
  const relative = relativeVn(syncedAt, now);
  const absolute = absoluteVn(syncedAt);

  return (
    <div className="card sandbox-connection" data-testid="sandbox-connection">
      <p className="eyebrow">{SANDBOX_CONNECTION_TITLE}</p>
      <dl className="reviewer-sim__facts">
        <dt>Shop</dt>
        <dd>{shop.name}</dd>
        {shop.tiktok_shop_code ? (
          <>
            <dt>Mã shop TikTok</dt>
            <dd>{shop.tiktok_shop_code}</dd>
          </>
        ) : null}
        <dt>Trạng thái</dt>
        <dd data-testid="sandbox-connection-status">{connected
            ? SANDBOX_CONNECTED_LABEL
            : connection.status === "needs_reauth"
              ? SANDBOX_NEEDS_REAUTH_LABEL
              : connection.status}</dd>
        {authorised ? (
          <>
            <dt>Ủy quyền</dt>
            <dd>Ủy quyền lúc {authorised}</dd>
          </>
        ) : null}
        <dt>Đồng bộ</dt>
        <dd data-testid="sandbox-synced-at">
          {absolute ? `Đồng bộ lúc ${absolute}${relative ? ` (${relative})` : ""}` : "Chưa đồng bộ"}
        </dd>
      </dl>
      {connection.scopes.length > 0 ? (
        <details className="sandbox-connection__scopes">
          <summary>Quyền đã cấp ({connection.scopes.length})</summary>
          <ul>
            {connection.scopes.map((scope) => (
              <li key={scope}>{scope}</li>
            ))}
          </ul>
        </details>
      ) : null}
      <div className="qv-dialog__actions">
        <button className="qv-btn qv-btn--secondary" disabled={busy || countdown > 0} onClick={onSync} type="button">
          {countdown > 0 ? `${SANDBOX_SYNC_LABEL} (${countdown}s)` : SANDBOX_SYNC_LABEL}
        </button>
      </div>
      {notice === "syncing" ? (
        <p className="qv-status-line" role="status">
          {SANDBOX_SYNCING}
        </p>
      ) : null}
      {notice === "unavailable" || notice === "error" ? (
        <p className="qv-inline-error" role="alert">
          {notice === "unavailable" ? SANDBOX_SYNC_UNAVAILABLE : SANDBOX_SYNC_ERROR}
        </p>
      ) : null}
    </div>
  );
}

/** Tổng quan's connection card (batch-1201: a TikTok shop's `/` now opens `/tong-quan`); a seller gets nothing. */
export function SellerSandboxConnection() {
  const sandbox = useSandboxReviewer();
  const state = useShopReportOptional()?.state;
  if (!sandbox || !state || !("shop" in state)) return null;
  return (
    <div className="sa-page">
      <SandboxConnectionCard shopId={state.shop.id} token={state.token} />
    </div>
  );
}
