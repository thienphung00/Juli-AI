"use client";

import { useEffect, useState } from "react";

import { splitMachines } from "../../lib/connector-pairing";
import { opsApi, type OpsApi } from "../../lib/ops/api";
import type { NavPlatform } from "../../lib/app-navigation";
import { PlatformLabels } from "../../lib/platform-labels";
import { fmtWhen } from "../../lib/ops/format";
import { isoToDisplay } from "../date-field";
import type { ConnectorProblem, IngestTokenRow, PairingCode } from "../../lib/ops/types";
import { C, card } from "./ops-shell";

/**
 * "Kết nối dữ liệu" on every shop's Ops page. "Tạo mã kết nối" gives the Juli
 * Connector (or the export loader) a 10-minute code. Connected sources can be
 * revoked ("Thu hồi"). Contract shops are no longer created from Ops.
 */

const BUTTON = {
  font: "inherit",
  fontSize: 14,
  fontWeight: 600,
  color: "#ffffff",
  background: C.pinkStrong,
  border: 0,
  borderRadius: 10,
  minHeight: 40,
  padding: "0 16px",
  cursor: "pointer",
} as const;

const SECONDARY = { ...BUTTON, color: C.ink, background: "#ffffff", border: `1px solid ${C.line}` } as const;

type ConsentApi = Partial<Pick<OpsApi, "createPairingCode" | "ingestTokens" | "revokeIngestToken" | "revokeInactiveIngestTokens">> & {
  readonly connectorProblems?: (shopId: string) => Promise<ProblemsAnswer>;
};

/** The Connector's post results inside a `done:<dataset>=<result>,...` outcome (scheduler.ts jobOutcome). */
function doneLabel(head: string): string {
  const results = head
    .slice("done".length + 1)
    .split(",")
    .map((pair) => pair.split("=")[1] ?? "")
    .filter((v) => v !== "");
  const kind = (v: string) => v.split(":", 1)[0] ?? v;
  if (results.some((v) => ["rejected", "drift", "refused", "unpaired", "stopped"].includes(kind(v)))) return "Juli từ chối dữ liệu";
  if (results.some((v) => v === "posted" || v === "queued")) return "Đã gửi dữ liệu";
  if (results.length > 0 && results.every((v) => v === "empty" || v === "ignored")) return "Không có dữ liệu mới";
  return "Đã đọc xong";
}

const BLOCKED: Readonly<Record<string, string>> = {
  login: "Cần đăng nhập",
  login_suspect: "Đăng nhập đáng ngờ, cần xác minh",
  captcha: "Cần giải CAPTCHA",
  password_recheck: "Cần nhập lại mật khẩu",
  no_permission: "Không có quyền",
  traffic_check: "Shopee yêu cầu xác minh lưu lượng",
};

/** D736: the Ops label of a reader stopped on its lane / job cap: the popup's words (the day's budget keeps "Chờ hạn mức"). */
export const WAITING_LANE_LABEL = "Đủ lượt hôm nay";

const HEADS: Readonly<Record<string, string>> = {
  error: "Lỗi",
  timeout: "Quá thời gian",
  needs_template: "Chưa có mẫu",
  open_failed: "Không mở được trang",
  waiting_budget: "Chờ hạn mức",
  waiting_lane: WAITING_LANE_LABEL,
  waiting_data: "Dữ liệu chưa sẵn sàng",
  partial: "Đọc chưa đủ",
  no_campaigns: "Chưa có chiến dịch",
  no_group_campaigns: "Chưa có chiến dịch nhóm",
  no_orders: "Chưa có đơn hoàn thành",
  no_new_orders: "Không có đơn mới",
  no_items: "Chưa có sản phẩm",
  not_available: "Shopee chưa có dữ liệu",
  refused: "Shopee từ chối",
  soft_refused: "Shopee từ chối một phần",
};

function headLabel(part: string): string {
  const [head = "", detail] = part.trim().split(":");
  if (head === "done") return doneLabel(part.trim());
  if (head === "blocked") return (detail ? BLOCKED[detail] : undefined) ?? "Cần xác minh";
  return HEADS[head] ?? part.trim();
}

/**
 * F4.13 + B8: a reader outcome other than done / fresh / skipped, in a few words. An outcome can be several
 * outcomes joined by "|" (a run reads one reader more than once): each part is labelled, in order.
 */
export function problemLabel(outcome: string): string {
  const labels = outcome
    .split("|")
    .filter((part) => part.trim() !== "")
    .map(headLabel);
  return [...new Set(labels)].join(" · ");
}

/** What the connector-problems route sends (reader_problems.py, D379) and the orders alert of the freshness check. */
type ProblemRow = ConnectorProblem & { readonly reason?: string | null; readonly day?: string | null };
type ProblemsAnswer = { readonly data: readonly ProblemRow[]; readonly orders_unread_hours?: Readonly<Record<string, number>> | null };

export function OpsShopConsent({
  shopId,
  canEdit,
  api = opsApi,
  platform = "shopee",
}: {
  readonly shopId: string;
  readonly canEdit: boolean;
  readonly api?: ConsentApi;
  /** D399: the shop's marketplace names its seller back office. */
  readonly platform?: NavPlatform;
}) {
  return (
    <div style={{ ...card, gap: 10 }}>
      <OpsShopConnector api={api} canEdit={canEdit} platform={platform} shopId={shopId} />
    </div>
  );
}

function OpsShopConnector({ shopId, canEdit, api, platform }: { readonly shopId: string; readonly canEdit: boolean; readonly api: ConsentApi; readonly platform: NavPlatform }) {
  const [code, setCode] = useState<PairingCode | null>(null);
  const [tokens, setTokens] = useState<readonly IngestTokenRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [epoch, setEpoch] = useState(0);
  const [showOld, setShowOld] = useState(false);
  const [problems, setProblems] = useState<readonly ProblemRow[]>([]);
  const [unread, setUnread] = useState<Readonly<Record<string, number>>>({});

  useEffect(() => {
    let live = true;
    if (!api.connectorProblems) return;
    api
      .connectorProblems(shopId)
      .then((r) => {
        if (!live) return;
        setProblems(r.data);
        setUnread(r.orders_unread_hours ?? {});
      })
      .catch(() => {
        if (!live) return;
        setProblems([]);
        setUnread({});
      });
    return () => {
      live = false;
    };
  }, [api, shopId]);

  useEffect(() => {
    let live = true;
    if (!api.ingestTokens) return;
    api
      .ingestTokens(shopId)
      .then((r) => live && setTokens(r.data))
      .catch(() => live && setError("Không tải được danh sách kết nối."));
    return () => {
      live = false;
    };
  }, [api, shopId, epoch]);

  const issue = async () => {
    if (!api.createPairingCode) return;
    setBusy(true);
    setError(null);
    try {
      setCode(await api.createPairingCode(shopId));
    } catch (e) {
      const status = (e as { status?: number }).status;
      setError(
        status === 429
          ? "Đã có 5 mã chưa dùng. Đợi mã cũ hết hạn (10 phút)."
          : status === 409
            ? "Shop chưa có đồng ý xử lý dữ liệu, nên mã kết nối chưa dùng được."
            : "Không tạo được mã. Thử lại sau.",
      );
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (tokenId: string) => {
    if (!api.revokeIngestToken) return;
    setError(null);
    try {
      await api.revokeIngestToken(shopId, tokenId);
      setEpoch((n) => n + 1);
    } catch {
      setError("Không thu hồi được. Thử lại sau.");
    }
  };

  const revokeOld = async () => {
    if (!api.revokeInactiveIngestTokens) return;
    setError(null);
    try {
      await api.revokeInactiveIngestTokens(shopId);
      setShowOld(false);
      setEpoch((n) => n + 1);
    } catch {
      setError("Không gỡ được máy cũ. Thử lại sau.");
    }
  };

  const { recent: active, old } = splitMachines(tokens);
  const row = (t: IngestTokenRow) => (
    <li key={t.id} style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 13 }}>
      <span>{t.client_label ?? "Nguồn không tên"}</span>
      <span style={{ color: C.muted2 }}>thấy lần cuối: {t.last_seen_at ?? t.last_used_at ? fmtWhen((t.last_seen_at ?? t.last_used_at) as string) : "chưa"}</span>
      {canEdit ? (
        <button onClick={() => void revoke(t.id)} style={{ ...SECONDARY, minHeight: 32, fontSize: 13, marginLeft: "auto" }} type="button">
          Thu hồi
        </button>
      ) : null}
    </li>
  );
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8, borderTop: `1px solid ${C.line}`, paddingTop: 10 }}>
      <h3 style={{ margin: 0, fontSize: 14, fontWeight: 700 }}>Kết nối dữ liệu</h3>
      <p style={{ margin: 0, fontSize: 13, color: C.muted }}>Nhập mã vào Juli Connector (hoặc công cụ tải file xuất) để gửi dữ liệu {PlatformLabels[platform].sellerCentre} của shop này.</p>
      {canEdit ? (
        <div>
          <button disabled={busy} onClick={() => void issue()} style={SECONDARY} type="button">
            {busy ? "Đang tạo…" : "Tạo mã kết nối"}
          </button>
        </div>
      ) : null}
      {code ? (
        <p aria-label="Mã kết nối" style={{ margin: 0, fontSize: 13 }}>
          <strong style={{ fontSize: 20, letterSpacing: 2, fontFamily: "ui-monospace, monospace" }}>{code.code}</strong>
          <span style={{ color: C.muted }}> · dùng một lần, hết hạn sau {Math.round(code.ttl_seconds / 60)} phút</span>
        </p>
      ) : null}
      <p style={{ margin: 0, fontSize: 13 }}>{active.length ? `${active.length} nguồn đang kết nối` : "Chưa có nguồn nào kết nối."}</p>
      {active.length ? (
        <ul style={{ margin: 0, padding: 0, listStyle: "none", display: "flex", flexDirection: "column", gap: 6 }}>
          {active.map(row)}
        </ul>
      ) : null}
      {old.length ? (
        <div data-testid="ops-old-machines">
          <button aria-expanded={showOld} onClick={() => setShowOld(!showOld)} style={{ ...SECONDARY, minHeight: 32, fontSize: 13 }} type="button">
            Máy cũ ({old.length})
          </button>
          {showOld ? (
            <>
              <ul style={{ margin: "8px 0", padding: 0, listStyle: "none", display: "flex", flexDirection: "column", gap: 6 }}>{old.map(row)}</ul>
              {canEdit ? (
                <button onClick={() => void revokeOld()} style={{ ...SECONDARY, minHeight: 32, fontSize: 13 }} type="button">
                  Gỡ tất cả máy cũ
                </button>
              ) : null}
            </>
          ) : null}
        </div>
      ) : null}
      {problems.length ? (
        <ul aria-label="Reader lỗi" style={{ margin: 0, padding: 0, listStyle: "none", display: "flex", flexDirection: "column", gap: 4 }}>
          {problems.map((p) => (
            <li key={p.reader} style={{ display: "flex", gap: 10, fontSize: 13 }}>
              <span style={{ fontWeight: 600 }}>{p.reader}</span>
              <span style={{ color: C.red }}>{problemLabel(p.outcome)}</span>
              {p.reason ? <span style={{ color: C.body }}>{p.reason}</span> : null}
              {p.day ? <span style={{ color: C.muted2 }}>ngày {isoToDisplay(p.day)}</span> : null}
              <span style={{ color: C.muted2 }}>từ {fmtWhen(p.since)}</span>
            </li>
          ))}
        </ul>
      ) : null}
      {Object.keys(unread).length ? (
        <ul aria-label="Đơn hàng chưa đọc" role="status" style={{ margin: 0, padding: 0, listStyle: "none", display: "flex", flexDirection: "column", gap: 4 }}>
          {Object.entries(unread)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([reader, hours]) => (
              <li key={reader} style={{ display: "flex", gap: 10, fontSize: 13 }}>
                <span style={{ fontWeight: 600 }}>{reader}</span>
                <span style={{ color: C.red }}>Đơn hàng chưa đọc</span>
                <span style={{ color: C.muted2 }}>{hours} giờ</span>
              </li>
            ))}
        </ul>
      ) : null}
      {error ? (
        <p role="alert" style={{ margin: 0, color: C.red, fontSize: 13 }}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
