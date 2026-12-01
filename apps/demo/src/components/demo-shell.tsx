"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { REVIEWER_READ_ONLY_TITLE, REVIEWER_SANDBOX_READ_ONLY_TITLE } from "../lib/reviewer/copy";
import { isLivePinReviewer, isReadOnlyPinReviewer, isSampleShopReviewer, isSandboxReviewer } from "../lib/reviewer/mode";
import { sampleShopRedirect } from "../lib/app-navigation";
import { installAuthRefresh } from "../lib/auth-refresh";
import { ReviewerGuideProvider, useGuideMark } from "../lib/reviewer/guide-context";
import { ReviewerProvider, clearReviewerSignIn, useReviewer } from "../lib/reviewer/reviewer-context";
import { resetReviewerSample } from "../lib/reviewer/sample-store";
import { clearActiveShop, storeActiveShop } from "../lib/shop-session";
import { storeReviewerRecord, type ReviewerShopOption } from "../lib/reviewer/session";
import { useJuliEnabled } from "../lib/juli/enabled";
import { useShopPlatformState } from "../lib/shopee-analytics/platform";
import { ShopReportProvider, useShopReport } from "../lib/shop-report/shop-report-context";
import { buildGoogleAuthorizeUrl, clearAuthSession } from "../lib/supabase-auth";
import { AppNavigation } from "./app-shell/app-navigation";
import { PermissionStrip } from "./app-shell/permission-strip";
import { ReviewerBanner } from "./app-shell/reviewer-banner";
import { TermStrip } from "./app-shell/term-strip";
import { TermsAcceptanceStrip } from "./app-shell/terms-acceptance-strip";
import { ShopHeader } from "./app-shell/shop-header";
import { ReviewerGuide } from "./reviewer/reviewer-guide";
import { DemoStateProvider, useDemoState } from "./demo-state";
import { LandingEntryProvider, showsSampleDemo, useLandingEntry, type LandingEntry } from "./landing-entry";
import { SellerViewProvider } from "./seller-view-context";

/**
 * The app shell (AC-8.5, ADR-109 decisions 1, 7, 8) — the layout every page
 * renders inside, following the sales demo video:
 *
 *   ┌ rail ┐┌ ShopHeader (avatar menu · shop · "Juli đang chạy …") ┐
 *   │ nav  ││ <main class="app-content">  ← the page (the slot)     │
 *   └──────┘└────────────────────────────────────────────────────────┘
 *
 * Below 768px the rail becomes a bottom bar (CSS only, same `<nav>`).
 * Pages fill the slot with their own content and start with
 * `AppPageHeader` (`app-shell/page-header.tsx`) for the eyebrow + h1.
 * No global stepper (decision 8), no assistance aside, no mode toggle: the
 * former header controls (Đăng nhập, Làm mới dữ liệu mẫu) and the former Cài đặt
 * tab live in the shop-avatar menu.
 */

/** The auth screen's own page: always bare (P34-F, D44.5). */
const AUTH_SCREEN_PATHS = new Set(["/auth/email"]);

/**
 * P34-F (D44.5): the signed-out sign-in screen renders WITHOUT the app shell
 * (no rail, no sample-shop header, no bottom tab bar). On `/` that is every
 * signed-out visit that is not showing the sample demo, and the moment before
 * the session and the entry choice are known (so the auth screen never
 * flashes inside the shell; a signed-in seller or a sample visitor gets the
 * shell one tick later, as they used to get "Đang tải…" inside it).
 */
export function rendersBare(
  pathname: string,
  status: string,
  entry: Pick<LandingEntry, "resolved" | "enteredReplay" | "forceDoor">,
): boolean {
  if (AUTH_SCREEN_PATHS.has(pathname)) return true;
  if (pathname !== "/") return false;
  if (status === "resolving") return true;
  if (status !== "anonymous") return false;
  return !entry.resolved || !showsSampleDemo(entry);
}

function DemoShellContent({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  const router = useRouter();
  const { feedback, resetMockState } = useDemoState();
  const { state, reload } = useShopReport();
  const platformState = useShopPlatformState(state);
  const juliEnabled = useJuliEnabled(state);
  const reviewer = useReviewer();
  const entry = useLandingEntry();
  const markGuide = useGuideMark();
  // P100 S2-C: the sample shop shows only the screens that work there; a hidden page goes to Tổng quan.
  const sampleShop = isSampleShopReviewer(reviewer);
  const sampleRedirect = sampleShop ? sampleShopRedirect(pathname) : null;

  useEffect(() => {
    if (sampleRedirect) router.replace(sampleRedirect);
  }, [sampleRedirect, router]);

  // Đăng nhập (issue #1907) stays a real link to Supabase Auth, resolved on
  // mount (never during SSR) with the same builder the landing door uses.
  const [googleHref, setGoogleHref] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setGoogleHref(buildGoogleAuthorizeUrl(`${window.location.origin}/auth/callback`));
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  const handleManualRefresh = () => {
    // P37: the sample store is tab-wide now — "Làm mới dữ liệu mẫu" starts it over too.
    resetReviewerSample();
    resetMockState();
    router.replace("/decisions");
  };

  // P32-E: "Đặt lại dữ liệu mẫu" — a fresh sample store, every sample view remounts.
  const handleResetSample = () => {
    resetReviewerSample();
    resetMockState();
  };

  // P74-A (D77): switch between the reviewer's pinned shops — the masked shop
  // (read-only, simulated) and Juli's sandbox shop (real writes). The record's
  // mode follows the chosen shop at once; a full load re-reads everything for it.
  const handleSwitchShop = (shop: ReviewerShopOption) => {
    if (!reviewer) return;
    resetReviewerSample();
    // P77: the page reloads below, so the guide step is saved first (synchronously).
    if (shop.mode === "sandbox") markGuide("switch");
    storeActiveShop({ id: shop.id, name: shop.name });
    // `agentCardApprove` described the pin left behind; "me" answers the new one after the load.
    storeReviewerRecord({
      ...reviewer,
      mode: shop.mode,
      writesEnabled: shop.writesEnabled,
      agentCardApprove: shop.mode === "sample" ? false : undefined,
    });
    window.location.assign("/");
  };

  // P77: the guide's step 4 reuses the shop menu's switch handler.
  const activeShopId = "shop" in state ? state.shop.id : null;
  const switchTarget = reviewer?.shops?.find((shop) => shop.mode === "sandbox" && shop.id !== activeShopId);
  // Already on the sandbox shop: nothing to switch to, the step is simply done.
  const guideSwitch = switchTarget ? () => handleSwitchShop(switchTarget) : () => markGuide("switch");

  const handleSignOut = () => {
    resetReviewerSample();
    clearAuthSession();
    clearActiveShop();
    clearReviewerSignIn();
    // A full load, so every provider re-resolves the (now absent) session.
    window.location.assign("/?entry=door");
  };

  // P32-A: in the partner trial account pinned to a real shop every write
  // control of every page is read-only (Duyệt runs a simulation); the API
  // refuses the writes anyway. P32-E (D42 amendment 2): in the sample shop
  // (no pin) nothing is read-only — every write runs in the in-memory sample
  // store, labelled "Mô phỏng", and no shop route is ever called. batch-1201 (#177): on a
  // live pin (the sandbox, the Shopee sample shop) the shop's rules (Cài đặt → Quy tắc) save
  // as a seller's; on a read-only pin the controls the API refuses are not shown.
  const page = reviewer && !reviewer.sample ? (
    <SellerViewProvider
      readOnly
      readOnlyTitle={isSandboxReviewer(reviewer) ? REVIEWER_SANDBOX_READ_ONLY_TITLE : REVIEWER_READ_ONLY_TITLE}
      rulesActions={isLivePinReviewer(reviewer)}
      hideRefused={isReadOnlyPinReviewer(reviewer)}
      simulateApprove
    >
      {children}
    </SellerViewProvider>
  ) : (
    children
  );

  if (rendersBare(pathname, state.status, entry)) {
    return <>{children}</>;
  }

  // The marketplace of an acting shop could not be read: never guess (a Shopee shop must not render as TikTok).
  if (platformState.phase === "error") {
    return (
      <div className="app-shell">
        <div className="qv-empty" data-testid="platform-error" role="alert">
          <p>Chưa tải được thông tin shop.</p>
          <button
            className="qv-link"
            onClick={() => {
              platformState.retry();
              reload();
            }}
            type="button"
          >
            Thử lại
          </button>
        </div>
      </div>
    );
  }

  // The marketplace of an acting shop is still being asked (or the shell is still resolving who the shop is):
  // neutral state, never any marketplace's chrome.
  const neutral = (
    <div className="app-shell">
      <p className="text-muted" role="status">
        Đang tải…
      </p>
    </div>
  );
  if (platformState.phase === "loading") return neutral;
  if (state.status === "loading") return neutral;

  // Narrowed: only "none" (no shop) and "ready" reach here, so the platform is known.
  const platform = platformState.platform;

  return (
    <div className="app-shell">
      <AppNavigation activePath={pathname} platform={platform} sampleShop={sampleShop} juliEnabled={juliEnabled === true} />
      <div className="app-shell__main">
        <ShopHeader
          googleHref={googleHref}
          onRefreshDemo={handleManualRefresh}
          onSignOut={handleSignOut}
          onSwitchShop={handleSwitchShop}
          reviewer={reviewer !== null}
          platform={platform}
          reviewerShops={reviewer?.shops ?? []}
          sampleShop={sampleShop}
          state={state}
        />
        {reviewer ? <ReviewerBanner onReset={handleResetSample} reviewer={reviewer} /> : null}
        <p aria-label="Phản hồi của Juli" aria-live="polite" className="juli-sr-only" role="status">
          {feedback}
        </p>
        {/* P50 (D68.8): signed-in sellers only; partner trial accounts and the sample never ask. */}
        {"token" in state && !reviewer ? <TermsAcceptanceStrip token={state.token} /> : null}
        {state.status === "ready" || (state.status === "empty" && platform === "tiktok") ? <TermStrip shopId={state.shop.id} token={state.token} /> : null}
        {(state.status === "ready" || (state.status === "empty" && platform === "tiktok")) && !reviewer ? <PermissionStrip shopId={state.shop.id} token={state.token} /> : null}
        <div className="app-shell__split">
          <main className="app-content">{sampleRedirect ? null : page}</main>
          <ReviewerGuide onSwitchToSandbox={guideSwitch} />
        </div>
      </div>
    </div>
  );
}

/** Juli Ops (P16) renders its own chrome: no seller shell, no seller providers. */
export function isOpsRoute(pathname: string): boolean {
  return pathname === "/ops" || pathname.startsWith("/ops/");
}

// P64: installed at module load (client only), before any child effect fires a /v1 call.
installAuthRefresh();

export function DemoShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "/";
  if (isOpsRoute(pathname)) {
    return <>{children}</>;
  }
  return (
    <DemoStateProvider>
      <ShopReportProvider>
        <ReviewerProvider>
          <ReviewerGuideProvider>
            <LandingEntryProvider readKey={pathname}>
              <DemoShellContent>{children}</DemoShellContent>
            </LandingEntryProvider>
          </ReviewerGuideProvider>
        </ReviewerProvider>
      </ShopReportProvider>
    </DemoStateProvider>
  );
}
