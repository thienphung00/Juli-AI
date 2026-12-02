"use client";

/**
 * Reviewer mode's context, without any network call site (fast track P32-A),
 * so components the anonymous door can reach may ask "is this a partner
 * trial account?" (`replay-module-graph.test.ts`). The provider that confirms
 * the account with the API lives in `reviewer-context.tsx`.
 */

import { createContext, useContext, type ReactNode } from "react";

import { clearActiveShop } from "../shop-session";
import { clearAuthSession } from "../supabase-auth";
import { clearReviewerRecord, type ReviewerRecord } from "./session";

export interface ReviewerMode {
  /** The confirmed (or stored, until confirmed) reviewer; null for a seller. */
  readonly reviewer: ReviewerRecord | null;
}

export const ReviewerContext = createContext<ReviewerMode>({ reviewer: null });

export function useReviewer(): ReviewerRecord | null {
  return useContext(ReviewerContext).reviewer;
}

/** P64 (D73): the reviewer is pinned to the live TikTok sandbox shop — real data, real writes. */
export function isSandboxReviewer(reviewer: ReviewerRecord | null): boolean {
  return reviewer?.mode === "sandbox" && reviewer.sample !== true;
}

/**
 * P100 S2-B: the reviewer is on the synthetic Shopee sample shop ("Dữ liệu mẫu",
 * mode "sample"): names shown, read-only, Duyệt / Thực thi simulated as on a
 * masked shop. Not the no-pin bundled sample (`reviewer.sample`).
 */
export function isSampleShopReviewer(reviewer: ReviewerRecord | null): boolean {
  return reviewer?.mode === "sample" && reviewer.sample !== true;
}

export function useSandboxReviewer(): boolean {
  return isSandboxReviewer(useReviewer());
}

/** P100 S2-C: the active pin is the sample shop — the screens show only what works there. */
export function useSampleShopReviewer(): boolean {
  return isSampleShopReviewer(useReviewer());
}

/**
 * batch-1201: a pin that takes the seller's own routes — the sample shop, or Juli's writable
 * sandbox (backend `api/reviewer._is_live`).
 */
export function isLivePinReviewer(reviewer: ReviewerRecord | null): boolean {
  return isSampleShopReviewer(reviewer) || (isSandboxReviewer(reviewer) && reviewer?.writesEnabled === true);
}

/**
 * A reviewer pinned to a shop the API keeps read-only (a masked pin, or a sandbox with writes off):
 * the seller's write, draft and download buttons are hidden. Not the no-pin bundled sample.
 */
export function isReadOnlyPinReviewer(reviewer: ReviewerRecord | null): boolean {
  return reviewer !== null && reviewer.sample !== true && !isLivePinReviewer(reviewer);
}

export function useReadOnlyPinReviewer(): boolean {
  return isReadOnlyPinReviewer(useReviewer());
}

/**
 * #58: the reviewer profile says `agent_card_approve: false` and Duyệt on an agent card would call the
 * approve route (a live pin), so the button is hidden. A masked pin's Duyệt is the simulation.
 */
export function isAgentCardApproveOff(reviewer: ReviewerRecord | null): boolean {
  if (!reviewer || reviewer.sample === true || reviewer.agentCardApprove !== false) return false;
  return reviewer.mode === "sample" || reviewer.mode === "sandbox";
}

export function useAgentCardApproveOff(): boolean {
  return isAgentCardApproveOff(useReviewer());
}

/** Test seam: render a fixed reviewer without storage or network. */
export function StaticReviewerProvider({
  reviewer,
  children,
}: {
  readonly reviewer: ReviewerRecord | null;
  readonly children: ReactNode;
}) {
  return <ReviewerContext.Provider value={{ reviewer }}>{children}</ReviewerContext.Provider>;
}

/** Where a denied reviewer is sent: the password form, with the reason. */
export function reviewerSignInHref(denial: string): string {
  return `/auth/email?doi-tac=${encodeURIComponent(denial)}#doi-tac`;
}

/** Sign a reviewer out of every store (session, active shop, reviewer record). */
export function clearReviewerSignIn(): void {
  clearAuthSession();
  clearActiveShop();
  clearReviewerRecord();
}
