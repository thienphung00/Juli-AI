/** Chat gaps item 1: a moved baseline shows the real day count and why, once. */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MetaLine } from "../answer-parts";

describe("MetaLine moved baseline", () => {
  it("adds the day count and the moved note", () => {
    render(<MetaLine meta={{ window_vi: "26/11–01/12", fresh_vi: "Số liệu đến hết 01/12", baseline_moved: true, window_days: 6 }} />);
    const line = document.querySelector(".juli-meta")!;
    expect(line).toHaveTextContent("6 ngày");
    expect(line).toHaveTextContent("Kỳ trước đã dời vì có ngày sale");
    expect(screen.getAllByText(/Số liệu đến hết 01\/12/)).toHaveLength(1);
  });
  it("does not repeat the reason when the sale line already gives it", () => {
    render(<MetaLine meta={{ window_vi: "a", sale_vi: "Kỳ trước dời vì 15/11 là ngày sale", baseline_moved: true, window_days: 6 }} />);
    expect(document.querySelector(".juli-meta")).not.toHaveTextContent("Kỳ trước đã dời");
  });
  it("an unmoved baseline adds nothing", () => {
    render(<MetaLine meta={{ window_vi: "a", window_days: 7 }} />);
    expect(document.querySelector(".juli-meta")).not.toHaveTextContent("7 ngày");
  });
});
