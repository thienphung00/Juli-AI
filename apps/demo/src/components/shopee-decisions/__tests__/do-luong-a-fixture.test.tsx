import { readFileSync } from "node:fs";
import { join } from "node:path";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DoLuongView } from "../do-luong";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { base } from "../../../lib/shopee-decisions/__tests__/measure-lifecycle-fixtures";
import { STATE_LABEL, type MeasureState } from "../../../lib/shopee-decisions/measure-lifecycle";
import { renderReco } from "./harness";

/** Session A's own card-state fixture (the API shape per state), read from the repo root. */
type Case = { name: string; api: { state: MeasureState; state_label: string; state_since: string; closed_at: string | null; closed_reason: string | null; can_replan: boolean } };
const A = JSON.parse(readFileSync(join(__dirname, "../../../../../../tests/unit/test_shopee_reco_card_states.json"), "utf8")) as { states: MeasureState[]; labels: Record<string, string>; cases: Case[] };

describe("A's card-state fixture", () => {
  it("the client fallback labels equal the server labels", () => {
    expect(STATE_LABEL).toEqual(A.labels);
  });

  it("every state and every case renders with its chip word and no crash", async () => {
    const missing = A.states.filter((s) => !A.cases.some((c) => c.api.state === s)); // A's cases skip some states: render those by label
    const cards = [...A.cases.map((c) => base({ card_id: c.name, ...c.api })), ...missing.map((s) => base({ card_id: `st-${s}`, state: s, state_label: A.labels[s]! }))];
    renderReco(<DoLuongView />, fakeReco({ measurements: { platform: "shopee", cards } }));
    await screen.findByTestId(`sd-dl-state-${A.cases[0]!.name}`);
    for (const c of A.cases) {
      const want = c.api.closed_reason === "khong_ket_luan" ? "Không kết luận" : c.api.state_label;
      expect(screen.getByTestId(`sd-dl-state-${c.name}`)).toHaveTextContent(want);
      const replan = within(screen.getByTestId(`sd-dl-${c.name}`)).queryByRole("link", { name: "Sửa kế hoạch" });
      expect(!!replan).toBe(c.api.state === "overdue" && c.api.can_replan);
    }
    expect(document.querySelectorAll(`[data-testid^="sd-dl-state-"]`).length).toBeGreaterThanOrEqual(A.states.length);
    for (const s of missing) expect(screen.getByTestId(`sd-dl-state-st-${s}`)).toHaveTextContent(A.labels[s]!);
  });
});
