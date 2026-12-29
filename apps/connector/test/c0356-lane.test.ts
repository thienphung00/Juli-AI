import { describe, expect, it } from "vitest";
import { mergeOutcome, outcomeRank, readerFailureOutcome } from "../src/platforms/shopee/background/scheduler";

/** 0.3.56 (D733): a lane / job cap is the job outcome `waiting_lane`; `waiting_budget` is the day's budget only. */
describe("waiting_lane is a stop, not a failure", () => {
  it("READER_FAIL_SKIP: a lane-capped reader is not a failed run, like a spent day budget", () => {
    expect(readerFailureOutcome("waiting_budget")).toBe(false);
    expect(readerFailureOutcome("waiting_lane")).toBe(false);
  });

  it("outcomeRank ranks waiting_lane like waiting_budget (blocked)", () => {
    expect(outcomeRank("waiting_lane")).toBe(outcomeRank("waiting_budget"));
    expect(outcomeRank("waiting_lane")).toBe(2);
  });

  it("mergeOutcome keeps a lane stop ahead of a finished read and behind an error", () => {
    expect(mergeOutcome("done:a=posted", "waiting_lane")).toBe("waiting_lane|done:a=posted");
    expect(mergeOutcome("waiting_lane", "timeout")).toBe("timeout|waiting_lane");
  });
});
