import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The backend parser's golden (`contracts/parity/orders_workbook.json`): the same two workbooks and
// the expected JSON must be what this folder's fixtures hold, so the browser parser is pinned to
// the backend's answer.
const FIXTURES = resolve(__dirname, "../__fixtures__");
const PARITY = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../../../contracts/parity/orders_workbook.json"), "utf-8"),
) as { expected: unknown; workbook_sha256: Record<string, string> };

describe("orders fixtures equal the backend golden", () => {
  it("has the same expected JSON", () => {
    expect(JSON.parse(readFileSync(resolve(FIXTURES, "orders-synthetic.expected.json"), "utf-8"))).toEqual(
      PARITY.expected,
    );
  });

  it.each(Object.keys(PARITY.workbook_sha256))("%s is byte-identical", (name) => {
    const hash = createHash("sha256").update(readFileSync(resolve(FIXTURES, name))).digest("hex");
    expect(hash).toBe(PARITY.workbook_sha256[name]);
  });
});
