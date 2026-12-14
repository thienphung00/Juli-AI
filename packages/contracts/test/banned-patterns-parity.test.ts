import { describe, expect, it } from "vitest";

import backend from "../../../contracts/parity/seller_copy_banned_patterns.json";
import shared from "../seller-copy-banned-patterns.json";

// The backend owns the banned-pattern source (services/agent/sanitize/data); this package's JSON is
// the web guard's copy. `contracts/parity/seller_copy_banned_patterns.json` is the backend side.
describe("seller-copy banned patterns", () => {
  it("equal the backend's source entry for entry", () => {
    expect(backend.patterns.length).toBeGreaterThan(0);
    expect(shared).toEqual(backend);
  });
});
