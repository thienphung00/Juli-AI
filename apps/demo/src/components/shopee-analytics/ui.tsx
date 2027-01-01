"use client";

import type { NavPlatform } from "../../lib/app-navigation";
import { PLATFORM_NAME_TABLE } from "../../lib/platform-labels";
import { useHostPlatform } from "../../lib/shopee-analytics/context";
import Link from "next/link";
import type { ReactNode } from "react";

import { DASH, pp, vnd, type Chip, type Tone } from "../../lib/shopee-analytics/format";
import { marginBasisHint, marginKnown } from "../../lib/shopee-analytics/margin-basis";
import type { ApiRefusal } from "../../lib/shopee-analytics/client";
import { shopeeImageSrc } from "../../lib/shopee-analytics/image-src";
import { useSampleShopReviewer } from "../../lib/reviewer/mode";
import { notMaterializedOf } from "../../lib/shopee-analytics/not-materialized";
import type { Resource } from "../../lib/shopee-analytics/use-resource";
import { shortDate } from "../../lib/vn-format";

/** Small pieces every Shopee shop screen uses (classes in `app/shopee-analytics.css`). */

export function toneClass(tone: Tone): string {
  return `sa-tone--${tone}`;
}

export function ChipView({ chip, invert = false, testId }: { readonly chip: Chip; readonly invert?: boolean; readonly testId?: string }) {
  const tone: Tone = chip.up === null ? "flat" : chip.up !== invert ? "up" : "down";
  return (
    <span className={`sa-chip sa-chip--${tone}`} data-testid={testId}>
      {chip.text}
    </span>
  );
}

/** Short label for a listing the platform no longer sells (DELETED, PLATFORM_DEACTIVATED); null for any other status. */
export function deadStatusLabel(status: string | null | undefined): string | null {
  if (status === "DELETED") return "Đã xoá";
  if (status === "PLATFORM_DEACTIVATED") return "Sàn đã gỡ";
  return null;
}

export { TextChip } from "./text-chip";

export function Section({
  title,
  hint,
  aside,
  children,
  testId,
}: {
  readonly title: string;
  readonly hint?: ReactNode;
  readonly aside?: ReactNode;
  readonly children: ReactNode;
  readonly testId?: string;
}) {
  return (
    <section className="sa-card" data-testid={testId}>
      <div className="sa-card__head">
        <h2 className="sa-h2">{title}</h2>
        {hint ? <span className="sa-hint">{hint}</span> : null}
        {aside ? <span className="sa-card__aside">{aside}</span> : null}
      </div>
      {children}
    </section>
  );
}

export function Eyebrow({ children }: { readonly children: string }) {
  return <div className="sa-eyebrow">{children}</div>;
}

export function PageHead({
  eyebrow,
  title,
  chips,
  info,
  right,
}: {
  readonly eyebrow: string;
  readonly title: string;
  readonly chips?: ReactNode;
  readonly info?: ReactNode;
  readonly right?: ReactNode;
}) {
  return (
    <header className="sa-head">
      <Eyebrow>{eyebrow}</Eyebrow>
      <div className="sa-head__line">
        <h1 className="sa-h1">{title}</h1>
        {chips}
        {info}
        {right ? <span className="sa-head__right">{right}</span> : null}
      </div>
    </header>
  );
}

export function InfoToggle({ children }: { readonly children: ReactNode }) {
  return (
    <details className="sa-info">
      <summary aria-label="Cách tính">i</summary>
      <div className="sa-info__body">{children}</div>
    </details>
  );
}

export function Notice({ tone = "warn", children, testId }: { readonly tone?: "warn" | "info"; readonly children: ReactNode; readonly testId?: string }) {
  return (
    <div className={`sa-notice sa-notice--${tone}`} data-testid={testId} role="status">
      {children}
    </div>
  );
}

export function Empty({ children, testId }: { readonly children: ReactNode; readonly testId?: string }) {
  return (
    <div className="sa-empty" data-testid={testId}>
      {children}
    </div>
  );
}

export function Bar({ pct, tone = "neutral" }: { readonly pct: number | null; readonly tone?: "neutral" | "green" | "red" | "pink" }) {
  const w = pct === null || !Number.isFinite(pct) ? 0 : Math.max(0, Math.min(100, pct));
  return (
    <span className="sa-bar" aria-hidden="true">
      <span className={`sa-bar__fill sa-bar__fill--${tone}`} style={{ width: `${w}%` }} />
    </span>
  );
}

/** The product's initials tile; with a photo (`src`: a URL or Seller Centre's bare image id) the photo fills it. */
export function Ini({ text, src }: { readonly text: string; readonly src?: string | null }) {
  const image = shopeeImageSrc(src);
  if (image) {
    return (
      <span className="sa-ini sa-ini--photo">
        <img alt="" src={image} />
      </span>
    );
  }
  return <span className="sa-ini">{text}</span>;
}

export function initialsOf(name: string | null | undefined): string {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return DASH;
  return words
    .slice(0, 2)
    .map((w) => Array.from(w)[0] ?? "")
    .join("")
    .toLocaleUpperCase("vi-VN");
}

export function PillLink({ href, active, children, label }: { readonly href: string; readonly active: boolean; readonly children: ReactNode; readonly label?: string }) {
  return (
    <Link aria-current={active ? "true" : undefined} aria-label={label} className={`sa-pill${active ? " sa-pill--on" : ""}`} href={href}>
      {children}
    </Link>
  );
}

const SAMPLE_NO_DATA = { title: "Shop chưa có dữ liệu Shopee", body: "Số liệu sẽ hiện ở đây khi có dữ liệu." } as const;

const SHARED_REFUSAL_COPY: Record<Exclude<ApiRefusal, "not-shopee" | "no-data">, { title: string; body: string }> = {
  "not-found": {
    title: "Không tìm thấy sản phẩm này",
    body: "Mã sản phẩm không có trong dữ liệu của shop. Quay lại danh sách Sản phẩm để chọn lại.",
  },
  invalid: {
    title: "Kỳ xem không hợp lệ",
    body: "Chọn lại khoảng thời gian (ngày kết thúc phải sau ngày bắt đầu).",
  },
  "not-materialized": {
    title: "Số liệu kỳ này chưa sẵn sàng",
    body: "Juli chưa dựng xong số liệu theo ngày của kỳ này nên chưa hiện con số nào. Thử lại sau ít phút.",
  },
  failed: {
    title: "Chưa tải được số liệu",
    body: "Đã có lỗi khi đọc số liệu. Thử tải lại trang; nếu vẫn lỗi, báo cho đội Juli.",
  },
};

/**
 * The copy of a refusal, by platform. The platform's own name appears only for the platform that has it:
 * a TikTok screen never says Shopee, whatever the refusal code; outside a host (platform null) the copy is neutral.
 */
export function refusalCopy(platform: NavPlatform | null, refusal: ApiRefusal, sample = false): { title: string; body: string } {
  if (refusal === "not-shopee") {
    return platform === "shopee"
      ? { title: "Shop này không phải shop Shopee", body: "Màn hình này dành cho shop Shopee. Shop TikTok dùng Trang chủ và Phân tích như trước." }
      : { title: "Chưa có số liệu cho shop này", body: "Thử tải lại trang; nếu vẫn lỗi, báo cho đội Juli." };
  }
  if (refusal === "no-data") {
    if (platform === "tiktok") return { title: `Shop chưa có dữ liệu ${PLATFORM_NAME_TABLE.tiktok}`, body: SAMPLE_NO_DATA.body };
    if (platform === null) return { title: "Shop chưa có dữ liệu", body: SAMPLE_NO_DATA.body };
    return sample
      ? SAMPLE_NO_DATA
      : { title: "Shop chưa có dữ liệu Shopee", body: "Khi Juli Connector hoặc tệp báo cáo đầu tiên được tải lên, số liệu sẽ hiện ở đây." };
  }
  return SHARED_REFUSAL_COPY[refusal];
}

/**
 * P99b: HTTP 409 `rows_not_materialized`. The message, the window and the missing days; no figures, and
 * nothing cached from an earlier answer (the resource that refused holds no data).
 */
export function NotMaterializedNotice({ error, testId = "sa-not-materialized" }: { readonly error: unknown; readonly testId?: string }) {
  const n = notMaterializedOf(error);
  if (!n) return null;
  return (
    <section className="sa-card" data-testid={testId} role="alert">
      <h2 className="sa-h2">Số liệu kỳ này chưa sẵn sàng</h2>
      <p className="sa-hint" data-testid="sa-nm-message">{n.message}</p>
      <p className="sa-hint" data-testid="sa-nm-detail">
        {n.window ? `Kỳ ${n.window}` : "Chưa rõ kỳ"}
        {n.missingDays !== null ? ` · thiếu số liệu ${n.missingDays} ngày${n.firstMissing ? `, từ ${shortDate(n.firstMissing)}` : ""}` : ""}
      </p>
    </section>
  );
}

/** The state of a resource that is not ready, or `null` when it is. */
export function ResourceState<T>({ resource, children }: { readonly resource: Resource<T>; readonly children: (data: T) => ReactNode }) {
  const sample = useSampleShopReviewer();
  const platform = useHostPlatform();
  if (resource.status === "loading") {
    return (
      <p className="sa-loading" role="status">
        Đang tải số liệu…
      </p>
    );
  }
  if (resource.status === "refused") {
    if (resource.refusal === "not-materialized" && notMaterializedOf(resource.error)) return <NotMaterializedNotice error={resource.error} />;
    // P100 S2-D4: the reviewer's sample shop has no Juli Connector, so its copy never names it.
    const copy = refusalCopy(platform, resource.refusal, sample);
    return (
      <section className="sa-card" data-testid={`sa-refusal-${resource.refusal}`} role="alert">
        <h2 className="sa-h2">{copy.title}</h2>
        <p className="sa-hint">{copy.body}</p>
      </section>
    );
  }
  return <>{children(resource.data)}</>;
}

/** P92 B-9: "giá" (selling price min-max, list price struck through when different) and "biên" with its basis label. */
export function priceText(p: { readonly price_min?: number | null; readonly price_max?: number | null }): string {
  const lo = p.price_min ?? null;
  const hi = p.price_max ?? null;
  if (lo === null && hi === null) return DASH;
  return lo !== null && hi !== null && Math.round(lo) !== Math.round(hi) ? `${vnd(lo)} – ${vnd(hi)}` : vnd(lo ?? hi);
}

export function PriceMargin({ p, margin }: { readonly p: { readonly price_min?: number | null; readonly price_max?: number | null; readonly list_price?: number | null; readonly margin_basis?: string }; readonly margin?: number | null }) {
  const struck = p.list_price != null && p.price_max != null && Math.round(p.list_price) > Math.round(p.price_max);
  const hint = marginBasisHint(p.margin_basis);
  return (
    <span className="sa-pm" data-testid="sa-price-margin">
      <span className="sa-pm__price">
        <span className="sa-fcell__label">Giá</span>
        <b>{priceText(p)}</b>
        {struck ? <s className="sa-hint">{vnd(p.list_price)}</s> : null}
      </span>
      <span className="sa-pm__margin">
        <span className="sa-fcell__label">Biên</span>
        <b>{marginKnown(p.margin_basis, margin) ? pp(margin ?? null, 1) : "chưa tính"}</b>
        {hint ? <span className="sa-hint">{hint}</span> : null}
      </span>
    </span>
  );
}

/** The days a "Số liệu đến" line may trail today (VN time) before a TikTok shop's line turns amber. */
export const THROUGH_STALE_AFTER_DAYS = 2;

/** Whole VN calendar days from `day` (ISO) to today; null when `day` is not a date. */
export function daysBehind(day: string, now: Date = new Date()): number | null {
  const [y, m, d] = day.slice(0, 10).split("-").map(Number);
  if (!y || !m || !d) return null;
  const vn = new Date(now.getTime() + 7 * 3600 * 1000);
  const today = Date.UTC(vn.getUTCFullYear(), vn.getUTCMonth(), vn.getUTCDate());
  return Math.round((today - Date.UTC(y, m - 1, d)) / 86_400_000);
}

/**
 * P100 B.5: "Số liệu đến 13/11", the last complete day of a section's data; nothing without it.
 * `watchStale` (TikTok seller screens, D852): amber once that day is more than
 * THROUGH_STALE_AFTER_DAYS behind today, so a stopped poll shows. Shopee leaves it off.
 */
export function DataThrough({ day, testId, watchStale = false }: { readonly day: string | null | undefined; readonly testId: string; readonly watchStale?: boolean }) {
  if (!day) return null;
  const [, m, d] = day.slice(0, 10).split("-");
  if (!m || !d) return null;
  const behind = watchStale ? daysBehind(day) : null;
  const stale = behind !== null && behind > THROUGH_STALE_AFTER_DAYS;
  return (
    <span className={`sa-fresh sa-through${stale ? " sa-fresh--stale" : ""}`} data-stale={stale ? "true" : undefined} data-testid={testId}>
      Số liệu đến {d}/{m}
    </span>
  );
}
