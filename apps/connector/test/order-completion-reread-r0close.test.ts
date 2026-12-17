// B10-empty-completed-at-x (Q172, owner yes): the backend's `order_lines_completion` day list names
// the order days holding a delivered order stored with no completion time (placed over 7 days ago).
// The orders job reads the order list back to the oldest such day its budget affords (the list
// answer carries complete_time once Shopee completes the order), every day until the time arrives.
// It does not widen the income queue (no `orderBackfill`): only the list is read further back.
import { describe, expect, it } from "vitest";
import { ORDER_LINES_COMPLETION } from "../src/platforms/shopee/config";
import { orderBackfillSinceDay, ordersSinceDay, planJobs } from "../src/platforms/shopee/background/scheduler";
import { parseReadDays } from "../src/platforms/shopee/background/catchup";

const TODAY = "2026-12-17";
const NOW = Date.UTC(2026, 11, 17, 3, 0, 0);
const holes = { order_lines_completion: ["2026-11-20", "2026-12-09"] };
const since = ordersSinceDay(TODAY, "2026-12-16");

describe("B10-empty-completed-at-x: the order list is read back to a delivered order with no completion time", () => {
  it("is the backend's key", () => {
    expect(ORDER_LINES_COMPLETION).toBe("order_lines_completion");
  });

  it("the read-days answer keeps the list", () => {
    const parsed = parseReadDays({ as_of: TODAY, contract: 2, datasets: { order_lines_completion: { missing: holes.order_lines_completion } } }, TODAY);
    expect(parsed?.datasets.order_lines_completion).toEqual(holes.order_lines_completion);
  });

  it("reads back to the oldest such day the budget affords", () => {
    expect(orderBackfillSinceDay(TODAY, since, holes, 550)).toBe("2026-11-20");
    expect(orderBackfillSinceDay(TODAY, since, holes, 150)).toBe("2026-12-09"); // 10 days of room
  });

  it("the orders job carries the day without widening the income queue", () => {
    const job = planJobs({ shopId: "s1", nowMs: NOW, stopped: new Set(), adsDone: [], readers: ["orders"], ordersCoveredDay: "2026-12-16", holes, holeRoom: 550, v2: true }).find((j) => j.id === "orders");
    expect(job).toEqual({ id: "orders", sinceDay: "2026-11-20" });
  });
});
