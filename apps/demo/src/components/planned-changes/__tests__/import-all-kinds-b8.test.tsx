import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { PlannedApplied, PlannedChangesApi, PlannedPreview, PlannedRow } from "../../../lib/planned-changes/types";
import { PlannedChangesPanel } from "../planned-changes-panel";

/**
 * B8-import-screen (7-E): the screen lists every kind the backend accepts (`all_kinds`), the columns a
 * sheet can fill (`input_columns`), and shows each refused row with its Vietnamese reason
 * (`not_writable`, `builder_refused`). The payloads below have the shape of
 * `planned_changes_common.overview()` / `preview_json()` (backend, tests/unit/test_planned_changes_all_kinds.py).
 */

const OVERVIEW = {
  sheet: "Kế hoạch",
  columns: [
    { key: "ref", label: "Mã (ref)" },
    { key: "item_id", label: "Mã sản phẩm" },
    { key: "kind", label: "Loại thay đổi" },
    { key: "after", label: "Sau" },
  ],
  kinds: [
    { key: "title", label: "Tên sản phẩm" },
    { key: "cover_image", label: "Ảnh bìa" },
  ],
  all_kinds: [
    { key: "title", label: "Tên sản phẩm" },
    { key: "cover_image", label: "Ảnh bìa" },
    { key: "voucher", label: "Mã Giảm Giá", required: ["value", "min_spend"], optional: ["scope", "start", "end"] },
    { key: "flash_sale", label: "Flash Sale Của Shop", required: ["value"], optional: ["start", "end"] },
    { key: "ads_roas_target", label: "Dịch vụ hiển thị · ROAS mục tiêu", required: ["campaign", "roas"], optional: ["start", "end"] },
    { key: "affiliate_commission", label: "Tiếp thị liên kết · Hoa hồng", required: ["commission"], optional: [] },
  ],
  input_columns: [
    { key: "campaign", label: "Chiến dịch" },
    { key: "budget", label: "Ngân sách ngày (đ)" },
    { key: "roas", label: "Mục tiêu ROAS" },
    { key: "min_spend", label: "Giá trị đơn hàng tối thiểu (đ)" },
    { key: "commission", label: "Hoa hồng (%)" },
  ],
  reasons: ["Kế hoạch tháng", "Khác"],
  min_window_days: 3,
  max_title_chars: 100,
};

const base = {
  before: "",
  after: "",
  reason: "",
  cost: null,
  date: null,
  window_days: null,
  depends_on: [],
  decision: null,
  decision_label: "chưa quyết định",
  status: "pending",
  status_label: "chưa",
  warnings: [],
  card: null,
} as const;

const OK: PlannedRow = { ...base, row: 2, ref: "R1", item_id: "111", change_kind: "voucher", change_label: "Mã Giảm Giá", action: "create", problems: [] };
const NOT_WRITABLE: PlannedRow = {
  ...base,
  row: 3,
  ref: "R2",
  item_id: "",
  change_kind: "ads_keywords",
  change_label: "Dịch vụ hiển thị · Từ khoá",
  action: "rejected",
  problems: [{ row: 3, ref: "R2", kind: "not_writable", label: "Loại này không tạo từ tệp", column: "Loại thay đổi", detail: "Juli không còn tạo thẻ từ khoá/giá thầu." }],
};
const BUILDER_REFUSED: PlannedRow = {
  ...base,
  row: 4,
  ref: "R3",
  item_id: "222",
  change_kind: "voucher",
  change_label: "Mã Giảm Giá",
  action: "rejected",
  problems: [{ row: 4, ref: "R3", kind: "builder_refused", label: "Trình tạo thẻ từ chối", column: "Sau", detail: "Giá trị voucher phải nhỏ hơn đơn tối thiểu." }],
};

const PREVIEW: PlannedPreview = {
  file_hash: "h".repeat(64),
  missing_columns: [],
  counts: { rows: 3, create: 1, advance: 0, unchanged: 0, rejected: 2, warnings: 0 },
  rows: [OK, NOT_WRITABLE, BUILDER_REFUSED],
  order: ["R1"],
};
const APPLIED: PlannedApplied = {
  number: 1,
  file_hash: PREVIEW.file_hash,
  reason: "Kế hoạch tháng",
  applied_at: "2026-12-09T03:00:00Z",
  created: 1,
  advanced: 0,
  executed: 0,
  unchanged: 0,
  rejected: 2,
  rows: [{ ref: "R1", code: "JC-001", action: "create", executed_on: null }],
};

function makeApi(): PlannedChangesApi {
  return {
    overview: vi.fn().mockResolvedValue(OVERVIEW),
    template: vi.fn().mockResolvedValue({ blob: new Blob(["x"]), filename: "de-xuat-ke-hoach-mau-1209.xlsx" }),
    preview: vi.fn().mockResolvedValue(PREVIEW),
    apply: vi.fn().mockResolvedValue(APPLIED),
    versions: vi.fn().mockResolvedValue([]),
    version: vi.fn(),
  } as unknown as PlannedChangesApi;
}

describe("Đề xuất kế hoạch: every kind the backend accepts", () => {
  it("lists all_kinds by label and the input columns of the sheet", async () => {
    render(<PlannedChangesPanel api={makeApi()} />);
    const kinds = await screen.findByTestId("planned-kinds");
    for (const label of ["Tên sản phẩm", "Ảnh bìa", "Mã Giảm Giá", "Flash Sale Của Shop", "Dịch vụ hiển thị · ROAS mục tiêu", "Tiếp thị liên kết · Hoa hồng"]) {
      // the list renders empty until the overview lands: wait for each label
      expect(await within(kinds).findByText(label)).toBeInTheDocument();
    }
    const columns = screen.getByTestId("planned-input-columns");
    for (const label of ["Chiến dịch", "Ngân sách ngày (đ)", "Mục tiêu ROAS", "Giá trị đơn hàng tối thiểu (đ)", "Hoa hồng (%)"]) {
      expect(columns).toHaveTextContent(label);
    }
  });

  it("shows the columns each kind reads, by the label of the column", async () => {
    render(<PlannedChangesPanel api={makeApi()} />);
    const roas = await screen.findByTestId("planned-kind-ads_roas_target");
    expect(roas).toHaveTextContent("Dịch vụ hiển thị · ROAS mục tiêu");
    expect(roas).toHaveTextContent("Chiến dịch");
    expect(roas).toHaveTextContent("Mục tiêu ROAS");
    const voucher = screen.getByTestId("planned-kind-voucher");
    expect(voucher).toHaveTextContent("Giá trị đơn hàng tối thiểu (đ)");
  });

  it("still renders when the backend sends no all_kinds (older API): the six listing kinds only", async () => {
    const api = makeApi();
    (api.overview as ReturnType<typeof vi.fn>).mockResolvedValue({ ...OVERVIEW, all_kinds: undefined, input_columns: undefined });
    render(<PlannedChangesPanel api={api} />);
    const kinds = await screen.findByTestId("planned-kinds");
    expect(await within(kinds).findByText("Tên sản phẩm")).toBeInTheDocument();
  });

  it("template download is unchanged", async () => {
    const api = makeApi();
    render(<PlannedChangesPanel api={api} />);
    fireEvent.click(await screen.findByRole("button", { name: "Tải mẫu .xlsx" }));
    await waitFor(() => expect(api.template).toHaveBeenCalledTimes(1));
  });
});

describe("Đề xuất kế hoạch: preview, refused rows, apply", () => {
  async function toCheck(api: PlannedChangesApi) {
    render(<PlannedChangesPanel api={api} />);
    const input = (await screen.findByLabelText("Chọn tệp kế hoạch")) as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["x"], "ke-hoach.xlsx")] } });
    return screen.findByTestId("planned-check");
  }

  it("each refused row shows its reason in Vietnamese beside the row ref", async () => {
    const check = await toCheck(makeApi());
    const rows = within(check).getAllByTestId("planned-row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("R2");
    expect(rows[1]).toHaveTextContent("Từ chối");
    expect(rows[1]).toHaveTextContent("Loại này không tạo từ tệp");
    expect(rows[1]).toHaveTextContent("Juli không còn tạo thẻ từ khoá/giá thầu.");
    expect(rows[2]).toHaveTextContent("Trình tạo thẻ từ chối");
    expect(rows[2]).toHaveTextContent("Giá trị voucher phải nhỏ hơn đơn tối thiểu.");
    expect(check).toHaveTextContent("2 từ chối");
  });

  it("a refused row with no label from the backend still gets a Vietnamese reason", async () => {
    const api = makeApi();
    const blank = { ...NOT_WRITABLE, problems: [{ ...NOT_WRITABLE.problems[0]!, label: "" }] };
    (api.preview as ReturnType<typeof vi.fn>).mockResolvedValue({ ...PREVIEW, rows: [OK, blank] });
    const check = await toCheck(api);
    expect(within(check).getAllByTestId("planned-row")[1]).toHaveTextContent("Loại này không tạo từ tệp");
  });

  it("preview then apply: the apply call carries the file, the reason and the previewed hash; refused rows are not written", async () => {
    const api = makeApi();
    const check = await toCheck(api);
    fireEvent.click(within(check).getByRole("button", { name: "Tiếp: áp dụng" }));
    expect(await screen.findByText(/1 dòng sẽ được ghi, 2 dòng từ chối không ghi gì/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Kế hoạch tháng" }));
    fireEvent.click(screen.getByRole("button", { name: "Áp dụng" }));
    const done = await screen.findByTestId("planned-applied");
    expect(done).toHaveTextContent("1 thẻ mới");
    expect(done).toHaveTextContent("2 dòng từ chối");
    expect(api.apply).toHaveBeenCalledWith(expect.any(File), "Kế hoạch tháng", PREVIEW.file_hash);
  });
});
