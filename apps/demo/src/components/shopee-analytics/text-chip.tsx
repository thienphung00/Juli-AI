import type { ReactNode } from "react";

import type { Tone } from "../../lib/shopee-analytics/format";

/** A word chip (state, verdict). Its own module so the TikTok Đo lường rows do not pull the Shopee analytics UI. */
export function TextChip({ tone, children }: { readonly tone: Tone | "warn" | "pink" | "info"; readonly children: ReactNode }) {
  return <span className={`sa-chip sa-chip--${tone}`}>{children}</span>;
}
