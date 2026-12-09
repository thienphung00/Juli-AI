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
 * `SCREEN_WALK tag=<tag> screens=N mismatches=X failed=F` (written to screen-summary.txt);
 * screenshots and the table stay on the VPS. Đơn and AOV are not on the Tổng quan headline: they
 * are listed as "not on screen", never compared.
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
  readonly overview: { path: string; ready: string; headline: readonly Headline[]; not_on_screen: readonly string[] };
  readonly tabs: readonly { name: string; path: string }[];
}
interface ApiFile {
  readonly window: { start: string; end: string };
  readonly shops: readonly { label: string; values: Record<string, string | null> }[];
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

test("screen walk: sample shop headline vs live_check API values", async ({ page }) => {
  const tag = env("LIVE_SCREEN_TAG");
  const out = env("LIVE_SCREEN_OUT_DIR");
  mkdirSync(out, { recursive: true });
  const api = JSON.parse(readFileSync(env("LIVE_SCREEN_API_JSON"), "utf8")) as ApiFile;
  const shop = api.shops[Number(process.env.LIVE_SCREEN_SHOP_INDEX ?? "0")];
  if (!shop) throw new Error("api.json has no shop at LIVE_SCREEN_SHOP_INDEX");
  const win = `ky=tuy-chon&tu=${api.window.start}&den=${api.window.end}`;
  const rows: string[] = [`window ${api.window.start}..${api.window.end} | ${shop.label}`];
  let screens = 0;
  let mismatches = 0;
  let failed = 0;

  await signIn(page);

  // Tổng quan: the headline numbers
  try {
    await page.goto(`${SCREENS.overview.path}?${win}`);
    await expect(page.getByTestId(SCREENS.overview.ready)).toBeVisible();
    await page.screenshot({ path: join(out, "tong-quan.png"), fullPage: true });
    screens += 1;
    for (const h of SCREENS.overview.headline) {
      const box = page.getByTestId(h.testid);
      const text = (await box.count()) ? ((await box.locator(h.value).first().textContent()) ?? "") : "";
      const shown = parseShown(text);
      const raw = shop.values[h.metric] ?? null;
      const want = raw === null ? null : Number(raw);
      const ok = shown.value === null || want === null ? shown.value === want : Math.abs(shown.value - want) <= shown.tolerance;
      if (!ok) mismatches += 1;
      rows.push(`  ${h.metric.padEnd(8)} screen=${text.trim() || "—"} api=${raw ?? "—"} ${ok ? "OK" : "MISMATCH"}`);
    }
    for (const m of SCREENS.overview.not_on_screen) rows.push(`  ${m.padEnd(8)} not on the Tổng quan headline`);
  } catch (err) {
    failed += 1;
    rows.push(`  tong-quan FAILED ${(err as Error).message.split("\n")[0]}`);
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

  const summary = `SCREEN_WALK tag=${tag} screens=${screens} mismatches=${mismatches} failed=${failed}`;
  writeFileSync(join(out, "screen.txt"), `${rows.join("\n")}\n${summary}\n`);
  writeFileSync(join(out, "screen-summary.txt"), `${summary}\n`);
  expect(mismatches + failed, "screen walk mismatches / failed screens (see screen.txt on the VPS)").toBe(0);
});
