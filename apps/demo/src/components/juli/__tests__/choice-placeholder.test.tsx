/** Chat gaps item 5: the deleted-product placeholder is never offered as a pick. */
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DELETED_PRODUCT_NAME, NeedsChoice } from "../answer-parts";

const data = (item: "product" | "metric") =>
  ({
    item,
    question_vi: "Sản phẩm nào?",
    options: [
      { label_vi: "Kem dưỡng da", value: "1" },
      { label_vi: DELETED_PRODUCT_NAME, value: "2" },
    ],
    pending: {},
  }) as never;

function show(item: "product" | "metric") {
  return render(<NeedsChoice data={data(item)} interactive templates={[]} onChoose={vi.fn()} onOther={vi.fn()} onTemplate={vi.fn()} />);
}

describe("NeedsChoice placeholder filter", () => {
  it("drops the deleted-product name from a product choice", () => {
    show("product");
    expect(screen.getByRole("button", { name: "Kem dưỡng da" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: DELETED_PRODUCT_NAME })).toBeNull();
  });
  it("leaves other choices alone", () => {
    show("metric");
    expect(screen.getByRole("button", { name: DELETED_PRODUCT_NAME })).toBeInTheDocument();
  });
});
