import { render, screen, within } from "@testing-library/react";
import type { JuliDataAnswerData } from "@juli/contracts";
import { describe, expect, it } from "vitest";

import { DataAnswer, gridOf } from "../answer-parts";
import { normalizeDataAnswer } from "../../../lib/juli/reduce";

const COLUMNS = ["Lượt xem", "Lượt click", "CTR", "Đơn hàng", "CTOR"];
const cell = (label_vi: string, value_vi: string, before_vi?: string) => ({
  label_vi,
  value_vi,
  ...(before_vi ? { before_vi, delta: { dir: "up" as const, text_vi: "+10 %" } } : {}),
});

const answer = {
  kind: "metric_list",
  title_vi: "Hiển thị và chuyển đổi",
  fresh_vi: "Số liệu đến hết 09/12",
  columns: COLUMNS,
  notes_vi: ["Shop chỉ có số liệu hiển thị từ 01/06/2026 (100 ngày)."],
  rows: [
    {
      label_vi: "Sản phẩm A",
      value_vi: "1,000",
      item_id: "1001",
      cells: [cell("Lượt xem", "1,000", "900"), cell("Lượt click", "50"), cell("CTR", "5.0 %"), cell("Đơn hàng", "5"), cell("CTOR", "10.0 %")],
    },
    {
      label_vi: "Sản phẩm B",
      value_vi: "2,000",
      cells: [cell("Lượt xem", "2,000"), cell("Lượt click", "40"), cell("CTR", "2.0 %"), cell("Đơn hàng", "2"), cell("CTOR", "5.0 %")],
    },
  ],
} as unknown as JuliDataAnswerData;

describe("traffic table in Chat (B10-chat-product-traffic-any-window-x)", () => {
  it("shows one row per product and one column per metric, with the previous window and the notes", () => {
    render(<DataAnswer data={normalizeDataAnswer(answer)} platform="shopee" />);
    const table = screen.getByRole("table");
    const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["Sản phẩm", ...COLUMNS]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole("link", { name: "Sản phẩm A" })).toBeTruthy();
    expect(rows[0]!.textContent).toContain("kỳ trước 900");
    expect(rows[1]!.textContent).toContain("2.0 %");
    expect(screen.getByText("Shop chỉ có số liệu hiển thị từ 01/06/2026 (100 ngày).")).toBeTruthy();
  });

  it("keeps the one-value list when the rows carry no cells", () => {
    const plain = { ...answer, columns: undefined, rows: [{ label_vi: "GMV", value_vi: "1 đ" }] } as unknown as JuliDataAnswerData;
    expect(gridOf(plain)).toBeNull();
    render(<DataAnswer data={plain} platform="shopee" />);
    expect(screen.getByRole("columnheader", { name: "Chỉ số" })).toBeTruthy();
  });
});
