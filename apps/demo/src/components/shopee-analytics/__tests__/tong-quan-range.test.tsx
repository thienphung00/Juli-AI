import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { channelSplit, fakeApi } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { TongQuanView } from "../tong-quan";
import { params, renderWith } from "./harness";

/** D828 (A6): a custom range asked to an unbuilt day shows the range the API answered for (ended at the last built day), never the asked end. */

describe("Tổng quan: the shown range is the API's window (D828)", () => {
  it("asked 22/12–28/12, 28/12 not built: shows 22/12–27/12", async () => {
    const clipped = channelSplit({ from: "2026-12-22", to: "2026-12-27", days: 6 });
    renderWith(<TongQuanView params={params("period=custom&from=2026-12-22&to=2026-12-28")} />, fakeApi({ split: clipped }));
    const range = await screen.findByTestId("sa-range");
    expect(range).toHaveTextContent(/^22\/12–27\/12$/);
    expect(range).not.toHaveTextContent("28/12");
  });
});
