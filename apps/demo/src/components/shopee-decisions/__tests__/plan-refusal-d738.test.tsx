import { configure, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ShopeeApiError } from "../../../lib/shopee-analytics/client";
import { fakePlan, plan } from "../../../lib/shopee-decisions/__tests__/plan-fixtures";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { DEMO_RECO_BASE } from "../../../lib/shopee-decisions/client";
import { createPlanApi } from "../../../lib/shopee-decisions/plan-client";
import { DecisionsView } from "../decisions-view";
import { params, renderReco } from "./harness";

configure({ asyncUtilTimeout: 4000 });

// D738: a plan move the backend refuses (the plan changed under the seller) answers 409
// proposal_bad_state with this one seller message, never a transition token ("plan_approve: sent -> ?").
const PLAN_CHANGED = "Kế hoạch đã thay đổi, vui lòng tải lại trang.";
const BODY = { detail: { code: "proposal_bad_state", message: PLAN_CHANGED } };

describe("D738 plan-move refusal", () => {
  it("the plan client turns the 409 body into an error carrying the seller message", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify(BODY), { status: 409 })) as unknown as typeof fetch;
    const api = createPlanApi({ base: DEMO_RECO_BASE, token: "t", shopId: "s1", fetchImpl: f });
    const err = await api.confirm({ acknowledgeBreaches: false }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ShopeeApiError);
    expect((err as ShopeeApiError).status).toBe(409);
    expect((err as ShopeeApiError).code).toBe("proposal_bad_state");
    expect((err as ShopeeApiError).message).toBe(PLAN_CHANGED);
  });

  it("the plan screen shows the seller message, not a transition token, when confirm is refused", async () => {
    const err = new ShopeeApiError(409, "proposal_bad_state", PLAN_CHANGED, BODY.detail);
    const api = fakePlan(plan(), { confirm: err });
    renderReco(<DecisionsView params={params("xem=ke-hoach")} />, fakeReco(), { plan: { api } });
    fireEvent.click(await screen.findByTestId("kh-confirm"));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Duyệt kế hoạch" }));
    await waitFor(() => expect(api.calls.some((c) => c.name === "confirm")).toBe(true));
    const alert = await screen.findByText(PLAN_CHANGED);
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert.textContent).toBe(PLAN_CHANGED);
    expect(document.body.textContent).not.toContain("->");
  });
});
