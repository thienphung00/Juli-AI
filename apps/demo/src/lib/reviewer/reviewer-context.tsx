"use client";

/**
 * Reviewer mode (fast track P32-A, D42): the app as a partner platform's
 * reviewer sees it — the reference shop masked, a persistent banner, every
 * write control read-only except Duyệt, which runs a simulation.
 *
 * Entered from the record the password sign-in stores
 * (`lib/reviewer/session.ts`), then confirmed with `GET /v1/reviewer/me`
 * on every load: an expired / revoked / unknown account is signed out and
 * sent to the sign-in page with the reason. Presentation only — the API
 * refuses every reviewer write on its own (contract §2).
 */

import { useEffect, useState, type ReactNode } from "react";

import { clearActiveShop, readActiveShop, storeActiveShop } from "../shop-session";
import { ensureFreshSession } from "../auth-refresh";
import { readAuthSession } from "../supabase-auth";
import { fetchReviewerMe, type ReviewerMeResult } from "./api-client";
import { ReviewerContext, clearReviewerSignIn, reviewerSignInHref } from "./mode";
import { clearReviewerRecord, readReviewerRecord, storeReviewerRecord, type ReviewerRecord } from "./session";

export { clearReviewerSignIn, reviewerSignInHref, StaticReviewerProvider, useReviewer } from "./mode";

/** `shopId`: the active shop (P74-A, D77), so "me" describes the pin switched to. */
type MeFetcher = (token: string, shopId?: string | null) => Promise<ReviewerMeResult>;

const defaultFetchMe: MeFetcher = (token, shopId) => fetchReviewerMe(token, undefined, shopId);
const defaultRedirect = (href: string) => window.location.assign(href);

export function ReviewerProvider({
  children,
  fetchMe = defaultFetchMe,
  redirect = defaultRedirect,
}: {
  readonly children: ReactNode;
  readonly fetchMe?: MeFetcher;
  readonly redirect?: (href: string) => void;
}) {
  const [reviewer, setReviewer] = useState<ReviewerRecord | null>(null);

  useEffect(() => {
    const record = readReviewerRecord();
    if (!record) return;
    if (!readAuthSession()) {
      clearReviewerRecord();
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => !cancelled && setReviewer(record), 0);
    // P64: refresh an (about to be) expired token before the confirmation call.
    void ensureFreshSession().then((session) => {
      if (cancelled || !session) return;
      return fetchMe(session.accessToken, readActiveShop()?.id ?? null);
    }).then((result) => {
      if (!result) return;
      if (cancelled) return;
      if (result.status === "reviewer") {
        const sample = result.me.shop === null;
        const next: ReviewerRecord = {
          platform: result.me.platform,
          expiresAt: result.me.expiresAt,
          sample,
          ...(result.me.mode ? { mode: result.me.mode } : {}),
          ...(result.me.writesEnabled ? { writesEnabled: true } : {}),
          ...(result.me.agentCardApprove === undefined ? {} : { agentCardApprove: result.me.agentCardApprove }),
          ...(result.me.shops && result.me.shops.length > 0 ? { shops: result.me.shops } : {}),
        };
        storeReviewerRecord(next);
        setReviewer(next);
        // P32-D: the pin was removed since sign-in — drop the stale shop and
        // reload into the sample (its alias would only be refused now).
        if (sample && readActiveShop()) {
          clearActiveShop();
          redirect("/");
        }
        // P64 (D73): a pin added since sign-in (e.g. the live sandbox shop) —
        // store it and reload, so the shell reads it instead of the sample.
        // P74-A (D77): "me" answers the active shop when it is still a pin, else
        // the DEFAULT pin (the first) — never merely the newest one.
        const pinned = result.me.shop;
        const active = readActiveShop();
        if (pinned && active?.id !== pinned.id) {
          storeActiveShop({ id: pinned.id, name: pinned.name });
          redirect("/");
        } else if (pinned && active && active.name !== pinned.name) {
          // Same shop, fresher name (a switch stores the menu's label first).
          storeActiveShop({ id: pinned.id, name: pinned.name });
        }
      } else if (result.status === "not_reviewer") {
        clearReviewerRecord();
        setReviewer(null);
      } else if (result.status === "denied" && result.denial !== "read_only" && result.denial !== "unconfigured") {
        clearReviewerSignIn();
        setReviewer(null);
        redirect(reviewerSignInHref(result.denial));
      }
      // A network error keeps the stored record: the banner stays, the API still guards.
    });
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [fetchMe, redirect]);

  return <ReviewerContext.Provider value={{ reviewer }}>{children}</ReviewerContext.Provider>;
}
