/**
 * The acting shop for the signed-in door (issue #1909, #1319's surviving
 * criterion): every authenticated backend call the demo makes is scoped by
 * an `X-Shop-Id` header the backend ownership-checks (`get_active_shop`),
 * and a seller with more than one shop must be able to tell which shop
 * they are acting as. The connect-shop screen writes this record when the
 * seller picks a shop; the signed-in Decisions and run surfaces read it —
 * one source of truth, `localStorage` (`persistent-storage.ts`, P11), same
 * lifetime as the auth session it accompanies (`supabase-auth.ts`'s
 * `AUTH_SESSION_STORAGE_KEY`).
 *
 * Pure browser-storage module: no network call site, no backend route
 * literal — safe in any module graph, including the anonymous replay
 * door's (ADR-094 decision 1), though nothing on that door reads it.
 */

import { clearAllCaches } from "./cache/store";
import { readPersistent, removePersistent, writePersistent } from "./persistent-storage";

export const ACTIVE_SHOP_STORAGE_KEY = "juli_demo_active_shop";

export interface ActiveShop {
  id: string;
  name: string;
}

export function storeActiveShop(shop: ActiveShop): void {
  if (typeof window === "undefined") {
    return;
  }

  // batch-8: a different shop must never see the previous shop's cached answers.
  if (readActiveShop()?.id !== shop.id) clearAllCaches();
  writePersistent(ACTIVE_SHOP_STORAGE_KEY, JSON.stringify(shop));
}

export function readActiveShop(): ActiveShop | null {
  if (typeof window === "undefined") {
    return null;
  }

  const raw = readPersistent(ACTIVE_SHOP_STORAGE_KEY);

  if (!raw) {
    return null;
  }

  try {
    const parsed = JSON.parse(raw) as Partial<ActiveShop>;

    if (typeof parsed.id !== "string" || parsed.id.length === 0) {
      return null;
    }

    return { id: parsed.id, name: typeof parsed.name === "string" ? parsed.name : "" };
  } catch {
    return null;
  }
}

export function clearActiveShop(): void {
  if (typeof window === "undefined") {
    return;
  }

  clearAllCaches();
  removePersistent(ACTIVE_SHOP_STORAGE_KEY);
  removePersistent(ACTIVE_BUSINESS_STORAGE_KEY);
}

/**
 * P101 W1: the business picked in the header switcher (Business ▾ → Shop ▾). A shop the seller
 * connects next joins it (`GET /v1/auth/tiktok/start?business_id=`); the backend re-checks that
 * the seller is a member.
 */
export const ACTIVE_BUSINESS_STORAGE_KEY = "juli_demo_active_business";

export function storeActiveBusiness(businessId: string | null): void {
  if (typeof window === "undefined") {
    return;
  }

  if (businessId) {
    writePersistent(ACTIVE_BUSINESS_STORAGE_KEY, businessId);
  } else {
    removePersistent(ACTIVE_BUSINESS_STORAGE_KEY);
  }
}

export function readActiveBusiness(): string | null {
  if (typeof window === "undefined") {
    return null;
  }

  const raw = readPersistent(ACTIVE_BUSINESS_STORAGE_KEY);
  return raw && /^[0-9a-f-]{36}$/i.test(raw) ? raw : null;
}
