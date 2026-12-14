import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const read = (name: string) => readFileSync(resolve(__dirname, "..", name), "utf-8");

describe("the demo copy never says applied for a simulated run", () => {
  it("simulated-copy.ts says it was a trial run", () => {
    const copy = read("simulated-copy.ts");
    expect(copy).toContain("Đã chạy thử");
    expect(copy).not.toContain("Đã áp dụng");
    expect(copy.toLowerCase()).not.toContain("đã cập nhật");
  });

  it("run-model.ts runs both chips through the one branch on run.simulated", () => {
    // P64 (D73.4): only the reviewer's live sandbox shop reads it as a real TikTok write.
    const runModel = read("run-model.ts");
    expect(runModel.split("if (!run.simulated)").length - 1).toBe(1);
    expect(runModel.split("appliedChip(run, sandboxShop)").length - 1).toBe(2);
  });
});
