import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The backend's sample-shop catalog posts these cover URLs (`contracts/parity/sample_shop_covers.json`,
// emitted by scripts/contracts/producers/parity_sample_shop_covers.py); each is a file in `public/`.
const COVERS = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../contracts/parity/sample_shop_covers.json"), "utf-8"),
) as string[];

describe("sample shop covers", () => {
  it("are all served from the demo's public folder", () => {
    expect(COVERS.length).toBeGreaterThan(0);
    for (const url of COVERS) {
      expect(existsSync(resolve(__dirname, "../../../public", url.replace(/^\//, ""))), url).toBe(true);
    }
  });
});
