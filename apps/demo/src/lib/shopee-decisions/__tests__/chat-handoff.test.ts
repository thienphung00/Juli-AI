import { afterEach, describe, expect, it } from "vitest";

import { takePendingCard } from "../chat-handoff";

afterEach(() => window.sessionStorage.clear());

describe("pending card validation", () => {
  it.each([
    ["not json", "{"],
    ["wrong shape", JSON.stringify({ card_id: 5 })],
    ["figures not a list", JSON.stringify({ card_id: "a", kind: "k", title: "t", figures: "x" })],
  ])("drops and clears %s", (_n, raw) => {
    window.sessionStorage.setItem("juli_pending_card", raw);
    expect(takePendingCard()).toBeNull();
    expect(window.sessionStorage.getItem("juli_pending_card")).toBeNull();
  });

  it("accepts a well-formed card", () => {
    const ok = { card_id: "a", code: null, kind: "k", title: "t", product_id: null, product_name: null, expected_lift: null, figures: [], verdict: null };
    window.sessionStorage.setItem("juli_pending_card", JSON.stringify(ok));
    expect(takePendingCard()).toEqual(ok);
  });
});
