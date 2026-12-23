// ETL-I4 (D601, Q234/Q235) phase 1: the SA origin is an OPTIONAL host only, with no static content
// script (a manifest content_scripts match is a host permission and would bring back the install
// warning Q234 avoids; Q239); the version is t2's to set; the popup asks once, from a click.
import { describe, expect, it } from "vitest";
import manifest from "../public/manifest.json";
import pkg from "../package.json";
import { SA_ORIGIN_PATTERN } from "../src/platforms/shopee/config";

const raw = import.meta.glob(["../public/popup.html", "../src/platforms/shopee/popup/popup.ts", "../scripts/build.mjs"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;
const html = raw["../public/popup.html"] as string;
const popup = raw["../src/platforms/shopee/popup/popup.ts"] as string;
const build = raw["../scripts/build.mjs"] as string;

describe("the manifest for the SA reader (A5)", () => {
  it("has the SA origin in optional_host_permissions only", () => {
    expect(SA_ORIGIN_PATTERN).toBe("https://www.shopeeanalytics.com/*");
    expect(manifest.optional_host_permissions).toContain(SA_ORIGIN_PATTERN);
    expect(manifest.host_permissions.some((h: string) => h.includes("shopeeanalytics"))).toBe(false);
  });

  it("declares no static content script on the SA origin (registered at runtime after the grant)", () => {
    const matches = manifest.content_scripts.flatMap((c: { matches: string[] }) => c.matches);
    expect(matches.some((m: string) => m.includes("shopeeanalytics"))).toBe(false);
  });

  it("keeps the version (0.3.48 is set by t2's release)", () => {
    expect(manifest.version).toBe("0.3.46");
    expect(pkg.version).toBe(manifest.version);
  });

  it("builds the SA hook and relay the runtime registration names", () => {
    expect(build).toContain('samarkethook: "src/platforms/shopee/page/sa-market-hook.ts"');
    expect(build).toContain('samarketcontent: "src/platforms/shopee/content/sa-market-content.ts"');
  });
});

describe("the popup's one SA permission request", () => {
  it("has a 'cho phép đọc ShopeeAnalytics' button, hidden until needed", () => {
    expect(html).toMatch(/<section id="sa-hosts"[^>]*hidden/);
    expect(html).toMatch(/<button id="sa-allow" type="button">Cho phép đọc ShopeeAnalytics<\/button>/);
  });

  it("asks for exactly the SA origin through the shared click-safe request", () => {
    expect(popup).toMatch(/wireHostButton\(el<HTMLButtonElement>\("sa-allow"\), saMissing/);
    expect(popup).toContain("ungrantedHosts([SA_ORIGIN_PATTERN])");
  });
});
