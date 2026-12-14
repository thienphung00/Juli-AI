import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The backend owns the answers of the Ops pages (regenerated through the real routes);
// `contracts/parity/ops_pages_responses.json` is the backend side of this folder's copy.
describe("p92-real-responses.json", () => {
  it("equals the backend's answers", () => {
    const here = JSON.parse(readFileSync(resolve(__dirname, "fixtures/p92-real-responses.json"), "utf-8"));
    const backend = JSON.parse(
      readFileSync(resolve(__dirname, "../../../../../../contracts/parity/ops_pages_responses.json"), "utf-8"),
    );
    expect(here).toEqual(backend);
  });
});
