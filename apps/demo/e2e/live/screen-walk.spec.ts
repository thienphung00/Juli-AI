import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test, type Page } from "@playwright/test";

/**
 * W52 T6 (owner D359/D360): after the live check, walk the seller screens on the PUBLIC site with
 * the SAMPLE shop login, read the Tổng quan headline (GMV, Lợi nhuận, Quảng cáo, Biên lợi nhuận)
 * and compare it with the API values live_check.py wrote for the same 7-day window
 * (`~/live-checks/<tag>/api.json`). Runs ON THE VPS only (infra/scripts/live-check-vps.sh);
 * credentials, base URL and the output folder come from the VPS env. The Actions log gets one line,
 * `SCREEN_WALK tag=<tag> screens=N mismatches=X failed=F[ stopped=no-shop|sign-in|switch]` (written to screen-summary.txt);
 * screenshots and the table stay on the VPS. Đơn and AOV are not on the Tổng quan headline: they
 * are listed as "not on screen", never compared.
 *
 * b9 (owner 2026-12-10): the script runs this spec once per kind (`LIVE_SCREEN_KIND`, default
 * "sample"). "sandbox" is the TikTok shop of the reviewer (test) account, safe to read and write:
 * the walk picks the api.json shop whose label starts with the kind, and after sign-in switches the
 * reviewer to the sandbox pin when the header shows another platform.
 */

const HERE = dirname(fileURLToPath(import.meta.url));
const SCREENS = JSON.parse(readFileSync(join(HERE, "screens.json"), "utf8")) as Screens;

interface Headline {
  readonly metric: string;
  readonly testid: string;
  readonly value: string;
}
interface Screens {
  readonly sign_in: { path: string; form: string; email_label: string; password_label: string; button: string };
  readonly overview: { path: string; ready: string; no_data: string; headline: readonly Headline[]; not_on_screen: readonly string[] };
  readonly tabs: readonly { name: string; path: string }[];
  readonly sandbox: {
    menu_button: string;
    switch_testid: string;
    switch_text: string;
    platform_line: string;
    platform_label: Record<string, string>;
  };
}
/** Thrown to leave the headline block early when a skipped shop shows the no-data card. */
const SKIP_HEADLINE = new Error("skip-headline");

interface ApiFile {
  readonly window: { start: string; end: string };
  readonly shops: readonly { label: string; skipped?: boolean; values: Record<string, string | null> }[];
}

function env(name: string): string {
  const v = process.env[name];
  if (!v) throw new Error(`${name} is not set (VPS env file)`);
  return v;
}

/** On-screen text → number and the display's own precision ("12.89 tr đ" → 12890000, ±5000). */
export function parseShown(text: string): { value: number | null; tolerance: number } {
  const t = text.replace(/ /g, " ").trim();
  if (!t || t === "—" || t === "-") return { value: null, tolerance: 0 };
  const sign = /^[−-]/.test(t) ? -1 : 1;
  const num = Number(t.replace(/^[−-]/, "").replace(/[^0-9.]/g, ""));
  if (!Number.isFinite(num)) return { value: null, tolerance: 0 };
  if (/tr\s*đ/.test(t)) return { value: sign * num * 1_000_000, tolerance: 5_000 + 1 };
  if (/%/.test(t)) return { value: sign * num, tolerance: 0.05 + 0.1 };
  return { value: sign * num, tolerance: 1 };
}

/**
 * B8 (hydration): the partner form is server-rendered, so the inputs exist before React attaches.
 * Text typed into them then is not in the component state, and `signInWithPassword` answers
 * "wrong" on the empty state without a network call ("Sai email hoặc mật khẩu"). React puts its
 * `__reactProps$…` key on every hydrated DOM node, so the form is ready once its element has it.
 */
async function waitForHydration(page: Page, formName: string): Promise<void> {
  await page.waitForFunction((name) => {
    const form = Array.from(document.querySelectorAll("form")).find((f) => f.getAttribute("aria-label") === name);
    return !!form && Object.keys(form).some((k) => k.startsWith("__reactProps$"));
  }, formName);
}

async function fillAndSubmit(page: Page): Promise<void> {
  const s = SCREENS.sign_in;
  const form = page.getByRole("form", { name: s.form });
  const email = form.getByLabel(s.email_label);
  const password = form.getByLabel(s.password_label);
  await email.fill(env("LIVE_SCREEN_EMAIL"));
  await password.fill(env("LIVE_SCREEN_PASSWORD"));
  // both fields must hold the value (never printed) before the click
  await expect(email).toHaveValue(env("LIVE_SCREEN_EMAIL"));
  await expect(password).toHaveValue(env("LIVE_SCREEN_PASSWORD"));
  await form.getByRole("button", { name: s.button }).click();
}

const LEFT_AUTH = (url: URL): boolean => !url.pathname.startsWith("/auth");

/** After the click: "left" the auth pages, "alert" (the error alert showed), or "none" after `ms`. */
async function signInOutcome(page: Page, ms: number): Promise<"left" | "alert" | "none"> {
  const alert = page.getByRole("form", { name: SCREENS.sign_in.form }).getByRole("alert");
  for (let waited = 0; waited < ms; waited += 250) {
    if (LEFT_AUTH(new URL(page.url()))) return "left";
    if (await alert.isVisible()) return "alert";
    await page.waitForTimeout(250);
  }
  return "none";
}

/** The api.json shop of this walk: the first whose label starts with the kind (`sample 0f0e… (shopee)`). */
function pickShop(api: ApiFile, kind: string): ApiFile["shops"][number] | undefined {
  const byKind = api.shops.find((s) => s.label.startsWith(`${kind} `));
  if (byKind || kind !== "sample") return byKind;
  return api.shops[Number(process.env.LIVE_SCREEN_SHOP_INDEX ?? "0")];
}

/**
 * b9: make the header show `platform` (the reviewer account holds a sample and a sandbox pin). Reads
 * the header's platform line; on another platform opens the shop menu, picks the sandbox pin (the
 * page reloads) and reads the line again. Throws when the header still shows another platform.
 */
async function ensurePlatform(page: Page, platform: string): Promise<void> {
  const sb = SCREENS.sandbox;
  const want = sb.platform_label[platform];
  if (!want) throw new Error(`no platform label for ${platform}`);
  const line = page.locator(sb.platform_line).first();
  await page.goto(SCREENS.overview.path);
  await expect(line).toBeVisible();
  if ((await line.textContent())?.includes(want)) return;
  await page.getByRole("button", { name: new RegExp(`^${sb.menu_button}`) }).click();
  // b10: with ONE switch target the app labels it just "Đổi shop" (SAMPLE_SHOP_SWITCH_LABEL), not the
  // sandbox shop's name: the named item when there is one, else the only item. The platform line
  // below still proves the walk landed on the right shop.
  const items = page.getByTestId(sb.switch_testid);
  await expect(items.first()).toBeVisible();
  const named = items.filter({ hasText: sb.switch_text });
  const only = (await named.count()) === 0 && (await items.count()) === 1;
  await (only ? items.first() : named.first()).click();
  await page.waitForLoadState("load");
  await page.goto(SCREENS.overview.path);
  await expect(line).toContainText(want);
}

async function signIn(page: Page): Promise<void> {
  const s = SCREENS.sign_in;
  await page.goto(s.path);
  await expect(page.getByRole("form", { name: s.form })).toBeVisible();
  await waitForHydration(page, s.form);
  await fillAndSubmit(page);
  if ((await signInOutcome(page, 15_000)) === "alert") {
    await waitForHydration(page, s.form);
    await fillAndSubmit(page); // refill and retry ONCE
  }
  await page.waitForURL(LEFT_AUTH);
}

test("screen walk: shop headline vs live_check API values", async ({ page }) => {
  const tag = env("LIVE_SCREEN_TAG");
  const out = env("LIVE_SCREEN_OUT_DIR");
  mkdirSync(out, { recursive: true });
  const api = JSON.parse(readFileSync(env("LIVE_SCREEN_API_JSON"), "utf8")) as ApiFile;
  const kind = process.env.LIVE_SCREEN_KIND ?? "sample";
  const shop = pickShop(api, kind);
  const win = `ky=tuy-chon&tu=${api.window.start}&den=${api.window.end}`;
  const rows: string[] = [`window ${api.window.start}..${api.window.end} | ${shop?.label ?? `no ${kind} shop`}`];
  let screens = 0;
  let mismatches = 0;
  let failed = 0;
  // b10: a fixed word for a walk that stopped before the screens (no-shop | sign-in | switch). The
  // batch-8 walk died in sign-in with no summary, so the public line said only `last-error="1 failed"`.
  let stopped = "";

  const finish = (): void => {
    const stop = stopped ? ` stopped=${stopped}` : "";
    const summary = `SCREEN_WALK tag=${tag} screens=${screens} mismatches=${mismatches} failed=${failed}${stop}`;
    writeFileSync(join(out, "screen.txt"), `${rows.join("\n")}\n${summary}\n`);
    writeFileSync(join(out, "screen-summary.txt"), `${summary}\n`);
    expect(mismatches + failed, "screen walk mismatches / failed screens (see screen.txt on the VPS)").toBe(0);
  };
  const stop = (word: string, err?: unknown): void => {
    failed += 1;
    stopped = word;
    rows.push(`  ${word} FAILED ${err ? (err as Error).message.split("\n")[0] : ""}`.trimEnd());
    finish();
  };

  if (!shop) {
    stopped = "no-shop";
    return stop(stopped);
  }
  try {
    await signIn(page);
  } catch (err) {
    stopped = "sign-in";
    return stop(stopped, err);
  }
  if (kind === "sandbox") {
    try {
      await ensurePlatform(page, /\((\w+)\)$/.exec(shop.label)?.[1] ?? "tiktok");
    } catch (err) {
      stopped = "switch"; // never compare another shop's screen with the sandbox values
      return stop(stopped, err);
    }
  }

  // Tổng quan: the headline numbers
  try {
    await page.goto(`${SCREENS.overview.path}?${win}`);
    // b10: a shop the API check skipped (no data in the window) shows the "no data" card, not the
    // tiles: that card is the right screen, and there are no numbers to compare.
    const tiles = page.getByTestId(SCREENS.overview.ready);
    const empty = page.locator(SCREENS.overview.no_data);
    await expect(shop.skipped ? tiles.or(empty).first() : tiles).toBeVisible();
    await page.screenshot({ path: join(out, "tong-quan.png"), fullPage: true });
    screens += 1;
    if (shop.skipped && !(await tiles.count())) {
      rows.push("  tong-quan no data in the window (skipped by the API check): the no-data card is shown");
      throw SKIP_HEADLINE;
    }
    for (const h of SCREENS.overview.headline) {
      const box = page.getByTestId(h.testid);
      const text = (await box.count()) ? ((await box.locator(h.value).first().textContent()) ?? "") : "";
      const shown = parseShown(text);
      const raw = shop.values[h.metric] ?? null;
      const want = raw === null ? null : Number(raw);
      // LC-screenwalk-empty-zero: a shop the API check skipped (no data) has no reference value; the
      // tiles then show their empty state, which is 0 or "—" and both are right.
      const emptyState = shop.skipped === true && want === null && (shown.value === null || shown.value === 0);
      const ok =
        emptyState ||
        (shown.value === null || want === null ? shown.value === want : Math.abs(shown.value - want) <= shown.tolerance);
      if (!ok) mismatches += 1;
      rows.push(`  ${h.metric.padEnd(8)} screen=${text.trim() || "—"} api=${raw ?? "—"} ${ok ? "OK" : "MISMATCH"}`);
    }
    for (const m of SCREENS.overview.not_on_screen) rows.push(`  ${m.padEnd(8)} not on the Tổng quan headline`);
  } catch (err) {
    if (err !== SKIP_HEADLINE) {
      failed += 1;
      rows.push(`  tong-quan FAILED ${(err as Error).message.split("\n")[0]}`);
    }
  }

  // The main tabs: each renders (status < 400, a body) and is screenshotted
  for (const tab of SCREENS.tabs) {
    try {
      const resp = await page.goto(`${tab.path}?${win}`);
      if (!resp || resp.status() >= 400) throw new Error(`HTTP ${resp?.status() ?? "none"}`);
      await page.waitForLoadState("networkidle");
      await page.screenshot({ path: join(out, `${tab.name}.png`), fullPage: true });
      screens += 1;
      rows.push(`  ${tab.name} OK`);
    } catch (err) {
      failed += 1;
      rows.push(`  ${tab.name} FAILED ${(err as Error).message.split("\n")[0]}`);
    }
  }

  finish();
});
