// ETL-I4 keyword half (Q249; D626 ask 8): Connector 0.3.51, no new permission (the optional SA host
// already covers the keyword page), and the keyword hook and relay bundles the runtime registration names.
import { describe, expect, it } from "vitest";
import manifest from "../public/manifest.json";
import pkg from "../package.json";

const raw = import.meta.glob(["../scripts/build.mjs"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const build = raw["../scripts/build.mjs"] as string;

describe("the keyword half's release (A8)", () => {
  it("is 0.3.54 in package.json and the manifest", () => {
    expect(pkg.version).toBe("0.3.54");
    expect(manifest.version).toBe("0.3.54");
  });

  it("adds no permission and no static content script for the SA origin", () => {
    expect(manifest.host_permissions.some((h: string) => h.includes("shopeeanalytics"))).toBe(false);
    expect(manifest.optional_host_permissions).toContain("https://www.shopeeanalytics.com/*");
    const matches = manifest.content_scripts.flatMap((c: { matches: string[] }) => c.matches);
    expect(matches.some((m: string) => m.includes("shopeeanalytics"))).toBe(false);
  });

  it("builds the keyword hook and relay the runtime registration names", () => {
    expect(build).toContain('sakeywordhook: "src/platforms/shopee/page/sa-keyword-hook.ts"');
    expect(build).toContain('sakeywordcontent: "src/platforms/shopee/content/sa-keyword-content.ts"');
  });
});
