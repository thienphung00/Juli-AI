import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { FILLABLE_CHANGE_KINDS } from "../model";

// The backend owns the list (fill_queue._KIND_OF); `contracts/parity/fillable_kinds.json` is its
// emitted copy (scripts/contracts/producers/parity_fillable_kinds.py).
const BACKEND_KINDS = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../../contracts/parity/fillable_kinds.json"), "utf-8"),
) as string[];

describe("FILLABLE_CHANGE_KINDS", () => {
  it("equals the kinds the backend fill queue can queue", () => {
    expect(BACKEND_KINDS.length).toBeGreaterThan(0);
    expect([...FILLABLE_CHANGE_KINDS].sort()).toEqual([...BACKEND_KINDS].sort());
  });
});
