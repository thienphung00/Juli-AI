import { readActiveShop } from "../shop-session";
import { readAuthSession } from "../supabase-auth";
import { sellerApis, warmTabs, type Tab } from "./prefetch";
import { dropWarm } from "./store";

/**
 * The boot waterfall (batch-8, tb4). On a reload the shell used to wait for `reviewer/me` and
 * `shops/me` before the first data call. Now the data calls of the tab being opened start at once,
 * with the token and the last-used shop id the browser already holds; the shell's own checks run
 * beside them. When the check names another shop, what was read for the stored one is dropped.
 */

const TAB_OF_PATH: Readonly<Record<string, Tab>> = {
  "/tong-quan": "tong-quan",
  "/phan-tich": "phan-tich",
  "/decisions": "quyet-dinh",
  "/san-pham": "du-lieu-shop",
};

let started = false;
let bootShop: string | null = null;

/** Starts the data calls of the current route. Once per page load. Returns the shop id it used, or null. */
export function startBootCalls(options: { pathname?: string; search?: string; fetchImpl?: typeof fetch } = {}): string | null {
  if (started || typeof window === "undefined") return null;
  const tab = TAB_OF_PATH[(options.pathname ?? window.location.pathname).replace(/\/+$/, "") || "/"];
  const session = readAuthSession();
  const shop = readActiveShop();
  if (!tab || !session || !shop) return null;
  started = true;
  bootShop = shop.id;
  // the window the screen will ask for (walk n15): the URL's, not the default one
  warmTabs([tab], sellerApis({ token: session.accessToken, shopId: shop.id, fetchImpl: options.fetchImpl }), options.search ?? window.location.search);
  return shop.id;
}

/** The shop check answered: if it is not the shop the boot used, nothing read for that one stays. */
export function settleBootShop(actual: string | null): void {
  if (bootShop && bootShop !== actual) dropWarm(bootShop);
  bootShop = null;
}

/** Test seam. */
export function resetBootForTests(): void {
  started = false;
  bootShop = null;
}
