/**
 * Fill jobs (P97 D85.6): what the Connector opens, fills and captures after an approval. The row type and the
 * hand-over address live here so lib never imports from components (split Phase 2, B2).
 */

export const FILL_HASH_KEY = "juli-fill";

const SELLER_CENTRE = "https://banhang.shopee.vn";

export type FillJobStatus = "queued" | "opened" | "filled" | "saved" | "captured" | "failed" | "cancelled";

export interface FillJobRow {
  readonly id: string;
  readonly kind: string;
  readonly version: number;
  readonly group_code: string | null;
  readonly status: FillJobStatus;
  readonly target: Record<string, unknown>;
  readonly captured_ref: string | null;
  readonly error: string | null;
  readonly open_path: string | null;
  /** F3: `mode` is "revert" for an undo job and "readback" for a read-back job; absent on forward jobs. */
  readonly payload?: { readonly mode?: string } | null;
  /** batch-1123-a E109: "Đã lưu trên Shopee · chưa đọc lại" when no reader confirms the save. */
  readonly status_note?: string | null;
}

/** The page address that hands one job to the Connector: only the job's id travels in it. */
export function fillJobHref(job: Pick<FillJobRow, "id" | "open_path">): string | null {
  return job.open_path && job.open_path.startsWith("/") ? `${SELLER_CENTRE}${job.open_path}#${FILL_HASH_KEY}=${job.id}` : null;
}
