import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import { formatUses } from "../../number-format";

import { VOUCHER_PER_BUYER_DEFAULT, ackText, breachNoun, breachVerb, breachWarnLines, breachesOf, cardOfVersion, measuringDaysLeft, queueLabel, rangeK, rangeTone, svk, titleCount, versionCode, versionFlag, versionTable, versionTag, versionsOf, vnWhenFull } from "../versions";
import type { CardVersion } from "../types";
import { ABSOLUTE_BREACH, OPERATING_BREACH, RESULT_A, titleCard, versionOf, versionedVoucher, voucherCard } from "./fixtures";

type Offer = NonNullable<NonNullable<NonNullable<CardVersion["result"]>["option"]>["cost"]["offers"]>[number];
const withOffer = (r: CardVersion["result"], ...offers: Offer[]): CardVersion["result"] =>
  r && r.option ? { ...r, option: { ...r.option, cost: { ...r.option.cost, offers } } } : r;
const voucherCols = (...vs: Partial<CardVersion>[]) => {
  const base = versionedVoucher();
  const versions = vs.map((v, i) => ({ ...base.versions![0]!, version: i + 1, ...v }));
  const card = { ...base, versions, certain: versions[0]!.certain!, predicted: versions[0]!.predicted! };
  const rows = versionTable(card, versions);
  return (k: string) => rows.find((r) => r.key === k)!.cells;
};
const R = RESULT_A;
const offer = (o: Partial<Offer> = {}): Offer => ({ label: "voucher", expected_uses: 6, per_use: 5000, total: 30_000, ...o });

describe("money to the nearest nghìn", () => {
  it("prints signed and ranged values like the artboards", () => {
    expect(svk(60_400)).toBe("+60,000 đ");
    expect(svk(-1_000)).toBe("−1,000 đ");
    expect(svk(null)).toBe("—");
    expect(rangeK(210_000, 60_000)).toBe("+60,000 đ – +210,000 đ");
    expect(rangeK(60_100, 59_900)).toBe("+60,000 đ");
    expect(rangeTone(10, 100)).toBe("up");
    expect(rangeTone(-100, -10)).toBe("down");
    expect(rangeTone(-10, 100)).toBe("plain");
  });
});

describe("queue and measuring", () => {
  it("labels the place in the product's queue", () => {
    expect(queueLabel(1)).toBe("#1 · Đang ở Quyết định");
    expect(queueLabel(4)).toBe("#4 · Xếp hàng");
    expect(queueLabel(null)).toBe("—");
  });

  it("counts the days left of the window, both ends included, in Vietnam time", () => {
    const now = new Date("2026-11-12T01:00:00Z");
    expect(measuringDaysLeft({ until: "2026-11-14" }, now)).toBe(3);
    expect(measuringDaysLeft({ until: "2026-11-12" }, now)).toBe(1);
    expect(measuringDaysLeft({ until: "2026-11-11" }, now)).toBe(0);
    expect(measuringDaysLeft(null, now)).toBe(0);
  });
});

describe("breaches never block, they are named", () => {
  it("reads floor and spend-cap breaches off one evaluation", () => {
    const card = voucherCard({ floor: { breaches: [OPERATING_BREACH], unknown_skus: [], ok: false }, spend: { shop_chi_per_day_now: 1, card_dchi_per_day: 1, shop_chi_per_day_after: 1_220_000, cap: 1_200_000, over_cap: true } });
    const bs = breachesOf(card);
    expect(bs.map((b) => b.type)).toEqual(["floor", "spend_cap"]);
    expect(breachNoun(bs)).toBe("chạm giá sàn và vượt trần chi");
    expect(breachVerb(bs)).toBe("vượt giá sàn và trần chi");
    expect(breachWarnLines(bs)).toEqual([
      "Giá sàn: BEP-S5-CB, khách trả 175,000 đ thấp hơn sàn vận hành 181,979 đ, thiếu 6,979 đ (chưa lỗ).",
      "Trần chi: chi marketing 1,220,000 đ / ngày vượt trần 1,200,000 đ, vượt 20,000 đ mỗi ngày.",
    ]);
  });

  it("says 'đang lỗ' under the absolute floor", () => {
    expect(breachWarnLines([{ type: "floor", ...ABSOLUTE_BREACH }])[0]).toContain("Giá sàn: BEP-S5-CB, khách trả 110,000 đ thấp hơn giá sàn tuyệt đối 121,176 đ, thiếu 11,176 đ (đang lỗ).");
  });

  it("the acknowledgement chip carries the time in Vietnam time", () => {
    expect(vnWhenFull("2026-11-04T03:15:00")).toBe("04/11/2026 10:15");
    expect(ackText([{ type: "floor" }], "2026-11-04T03:15:00")).toBe("Đã xác nhận vượt giá sàn · 04/11/2026 10:15");
    expect(ackText([{ type: "spend_cap" }], "2026-11-04T03:15:00")).toBe("Đã xác nhận vượt trần chi · 04/11/2026 10:15");
  });
});

describe("title limit (D-4)", () => {
  it("counts to 120 and says what is over", () => {
    expect(titleCount("a".repeat(117))).toMatchObject({ n: 117, over: false, tone: "warn", note: "Còn 3 ký tự." });
    expect(titleCount("a".repeat(120)).over).toBe(false);
    expect(titleCount("a".repeat(124))).toMatchObject({ over: true, tone: "down", note: "Quá 4 ký tự. Phần vượt không được lưu và Duyệt bị khoá." });
    expect(titleCount("a".repeat(50)).tone).toBe("up");
  });
});

describe("versions of a card", () => {
  it("a card from before P91 is one version", () => {
    const vs = versionsOf(voucherCard({ code: "JC-2611-0001" }));
    expect(vs).toHaveLength(1);
    expect(vs[0]).toMatchObject({ version: 1, code: "JC-2611-0001-V1", ranked: true, status: "ok" });
  });

  it("puts a version's evaluation over the card", () => {
    const card = versionedVoucher();
    const v2 = card.versions![1]!;
    const shown = cardOfVersion(card, v2);
    expect(shown.inputs).toEqual(v2.inputs);
    expect(shown.five_numbers).toBe(v2.five_numbers);
    expect(shown.title).toBe(card.title);
  });

  it("a refused version leaves the card as it is", () => {
    const card = versionedVoucher();
    const refused = { ...versionOf(card, 4, "Không tính được"), status: "refused", refusal: "cost_or_fee_unknown", five_numbers: undefined };
    expect(cardOfVersion(card, refused)).toBe(card);
    expect(versionTag(refused, 3)).toEqual({ text: "Không tính được", tone: "down" });
  });

  it("tags the engine's pick and the breaching ones; codes fall back to <card>-Vn", () => {
    const card = versionedVoucher();
    expect(versionTag(card.versions![0]!, 0)).toEqual({ text: "Juli đề xuất", tone: "pink" });
    expect(versionTag(card.versions![1]!, 1)).toEqual({ text: "Phiên bản", tone: "flat" });
    expect(versionTag(card.versions![2]!, 2)).toEqual({ text: "Chạm giá sàn", tone: "down" });
    expect(versionCode({ code: "JC-2611-0007" }, { version: 2, code: null })).toBe("JC-2611-0007-V2");
    expect(versionFlag({ status: "floor_breach" })).toBe("Chạm giá sàn");
    expect(versionFlag({ status: "ok" })).toBe("");
  });
});

describe("the side-by-side table", () => {
  it("a pass without giá vốn says it could not be checked, never a tick", () => {
    const base = versionedVoucher();
    const versions = base.versions!.map((v) => ({ ...v, floor: { breaches: [], unknown_skus: ["SKU1"], ok: true } }));
    const rows = versionTable({ ...base, versions }, versions);
    expect(rows.find((r) => r.key === "floor")!.cells[0]!.v).toBe("Chưa kiểm được (thiếu giá vốn)");
  });

  it("F5 (b): a within-noise Δ lợi nhuận keeps its P50 with the tag, not a dash", () => {
    const base = versionedVoucher();
    const versions = base.versions!.map((v) => ({ ...v, result: v.result ? { ...v.result, option: { ...(v.result.option ?? ({} as never)), estimable: true, within_noise: ["profit"] } as never } : v.result }));
    const rows = versionTable({ ...base, versions }, versions);
    const cell = rows.find((r) => r.key === "exp")!.cells[0]!;
    expect(cell.v).toBe("+1,900 đ/ngày · trong dao động");
  });

  it("a card with no cost shows no Chi phí or Hoà vốn row", () => {
    const base = versionedVoucher();
    const versions = base.versions!.map((v) => ({ ...v, result: v.result ? { ...v.result, cost_total: 0 } : v.result }));
    const rows = versionTable({ ...base, versions }, versions);
    expect(rows.map((r) => r.key)).not.toContain("chi");
    expect(rows.map((r) => r.key)).not.toContain("be");
  });

  it("has the artboard's rows, one cell per version, and flags the breaching column", () => {
    const card = versionedVoucher();
    const rows = versionTable(card, card.versions!);
    expect(rows.map((r) => r.label)).toEqual(["Δ GMV", "Δ lợi nhuận", "Chi phí", "Δ đơn", "Biên đóng góp", "Hoà vốn", "Giá sàn", "Số lượt dùng", "Giới hạn mỗi người mua", "Mức giảm tối đa", "Vì sao giống V1"]);
    expect(rows.every((r) => r.cells.length === 3)).toBe(true);
    const floor = rows.find((r) => r.key === "floor")!;
    expect(floor.cells[0]!.v).toBe("✓ Trên giá sàn vận hành");
    expect(floor.cells[2]).toMatchObject({ bad: true, tone: "down" });
    expect(floor.cells[2]!.v).toContain("✕ Khách trả 175,000 đ < sàn 181,979 đ (thiếu 6,979 đ)");
    const exp = rows.find((r) => r.key === "exp")!;
    expect(exp.cells[0]!.v).toBe("+1,900 đ/ngày"); // forecast grill F4: the P50 only
    expect(exp.cells[0]!.d).toContain("30 ngày: +57,000 đ");
    // one card, one number: no "chắc chắn" row; Chi phí is the stored result's
    expect(rows.find((r) => r.key === "sure")).toBeUndefined();
    expect(rows.find((r) => r.key === "chi")!.cells[0]).toMatchObject({ v: "63,000 đ", d: "30 ngày" });
    // a voucher is not ads: no Trần chi row unless it is breached
    expect(rows.find((r) => r.key === "cap")).toBeUndefined();
  });

  it("a change cell carries exactly one direction arrow", () => {
    const card = versionedVoucher();
    const rows = versionTable(card, card.versions!);
    for (const r of rows) for (const c of r.cells) expect((c.d.match(/[▲▼]/g) ?? []).length).toBeLessThanOrEqual(1);
    const withArrow = rows.flatMap((r) => r.cells).filter((c) => /[▲▼]/.test(c.d));
    expect(withArrow.every((c) => /^[▲▼] \S/.test(c.d))).toBe(true);
  });

  it("a voucher shows usage against its limit, the per-buyer limit, the max discount and why versions match; flows are per day and per order", () => {
    const base = versionedVoucher();
    const money = {
      ...base.predicted.money_per_month,
      days: 3,
      period: { days: 3, certain: { dgmv: 0, dprofit: -30_000, dchi: 30_000 }, total: { p10: { dgmv: 0, dorders: null, dprofit: -30_000 }, p50: { dgmv: 90_000, dorders: null, dprofit: 6000 }, p90: { dgmv: 200_000, dorders: null, dprofit: 40_000 } } },
      per_day: { certain: { dgmv: 0, dprofit: -10_000, dchi: 10_000 }, total: { p10: { dgmv: 0, dorders: null, dprofit: -10_000 }, p50: { dgmv: 30_000, dorders: null, dprofit: 2000 }, p90: { dgmv: 66_000, dorders: null, dprofit: 13_300 } } },
      per_order: { basis: "voucher_use" as const, orders_in_period: 6, certain: { dprofit: -5000, cost: 5000 }, total: { p10: { dprofit: -5000 }, p50: { dprofit: 1000 }, p90: { dprofit: 6600 } } },
      orders: { base_per_day: 2, total: { p10: { per_day: 2, period: 6, changes: false }, p50: { per_day: 2, period: 6, changes: false }, p90: { per_day: 2, period: 6, changes: false } } },
      aov: { base: 100_000, certain: 100_000, total: { p10: 103_000, p50: 108_000, p90: 112_000 } },
    };
    const mk = (limit: number, _capped: boolean, notes?: readonly string[]) => ({
      ...base.versions![0]!,
      inputs: { ...base.versions![0]!.inputs, quantity: limit, per_user_limit: 1, pct: 10, max_value: 20_000 },
      result: withOffer(base.versions![0]!.result, { label: "voucher", expected_uses: 6, per_use: 5000, total: 30_000, max_discount: { cap: 20_000, binding_orders: 0, qualifying_orders: 10 } }),
      predicted: { ...base.predicted, money_per_month: money },
      same_as_default_notes: notes,
    });
    const versions = [mk(10, false), mk(20, false, ["Giới hạn 20 lượt không đổi kết quả: dự kiến chỉ dùng 6 lượt trong 3 ngày, chưa chạm giới hạn."]), mk(5, true)];
    const card = { ...base, versions, certain: versions[0]!.certain!, predicted: versions[0]!.predicted! };
    const rows = versionTable(card, versions);
    const by = (k: string) => rows.find((r) => r.key === k)!;
    expect(by("usage").cells.map((c) => c.v)).toEqual(["Dùng 6 / 10 lượt", "Dùng 6 / 20 lượt", "Dùng 6 / 5 lượt"]);
    expect(by("usage").cells.map((c) => c.d)).toEqual(["chưa chạm giới hạn", "chưa chạm giới hạn", "chạm giới hạn"]);
    expect(by("same").cells[1]!.v).toContain("Giới hạn 20 lượt không đổi kết quả");
    expect(by("peruser").cells[0]!.v).toBe("1 lượt/người");
    expect(by("maxd").cells[0]!.d).toBe("chưa đơn nào chạm trần");
    // units: per day, per order, the whole period; never per month
    // one card, one number: Chi phí and Δ lợi nhuận are the version's stored result (its own days)
    expect(by("chi").cells[0]).toMatchObject({ v: "63,000 đ", d: "30 ngày" });
    expect(by("exp").cells[0]!.d).toContain("30 ngày: +57,000 đ");
    expect(rows.some((r) => r.label.includes("tháng") || r.sub.includes("tháng"))).toBe(false);
  });

  it("the usage row shows uses like the Số liệu panel: one decimal when not whole, never rounded (A 30/11)", () => {
    const by = voucherCols(
      { inputs: { value: 5000, quantity: 78 }, result: withOffer(R, offer({ expected_uses: 10.9278 })) },
      { inputs: { value: 5000, quantity: 78 }, result: withOffer(R, offer({ expected_uses: 1.2307 })) },
      { inputs: { value: 5000, quantity: 1 }, result: withOffer(R, offer({ expected_uses: 0.4 })) },
    );
    expect(by("usage").map((c) => c.v)).toEqual(["Dùng 10.9 / 78 lượt", "Dùng 1.2 / 78 lượt", "Dùng 0.4 / 1 lượt"]);
    expect(by("usage")[0]!.v).toContain(formatUses(10.9278));
  });

  it("voucher rows read the version's own offer and inputs: uses against the limit, capped, under the limit, no limit", () => {
    const o = withOffer(R, offer({ expected_uses: 6 }));
    const by = voucherCols(
      { inputs: { value: 5000, quantity: 10 }, result: o },
      { inputs: { value: 5000, quantity: 6 }, result: o },
      { inputs: { value: 5000, quantity: 5 }, result: o },
      { inputs: { value: 5000 }, result: o },
    );
    expect(by("usage").map((c) => c.v)).toEqual(["Dùng 6 / 10 lượt", "Dùng 6 / 6 lượt", "Dùng 6 / 5 lượt", "Dùng 6 / không giới hạn lượt"]);
    expect(by("usage").map((c) => c.d)).toEqual(["chưa chạm giới hạn", "chạm giới hạn", "chạm giới hạn", ""]);
  });

  it("the per-buyer limit comes from the version's inputs", () => {
    const o = withOffer(R, offer());
    const by = voucherCols({ inputs: { per_user_limit: 2 }, result: o }, { inputs: {}, result: o });
    expect(by("peruser").map((c) => c.v)).toEqual(["2 lượt/người", "1 lượt/người"]);
  });

  it("an unset per-buyer limit shows what the fill sheet sends, never Không đặt (B-perbuyer 30/11)", () => {
    const o = withOffer(R, offer());
    const by = voucherCols({ inputs: {}, result: o }, { inputs: { per_user_limit: null }, result: o });
    expect(by("peruser").map((c) => c.v)).toEqual([`${VOUCHER_PER_BUYER_DEFAULT} lượt/người`, `${VOUCHER_PER_BUYER_DEFAULT} lượt/người`]);
    const py = readFileSync(resolve(__dirname, "../../../../../../backend/src/juli_backend/services/shopee_recommendations/sheet.py"), "utf-8");
    expect(py).toMatch(new RegExp(`^VOUCHER_PER_BUYER_DEFAULT = ${VOUCHER_PER_BUYER_DEFAULT}$`, "m"));
  });

  it("a percent voucher's cap binds or not from the offer's max_discount", () => {
    const by = voucherCols(
      { inputs: { pct: 10, max_value: 20_000 }, result: withOffer(R, offer({ max_discount: { cap: 20_000, binding_orders: 3, qualifying_orders: 10 } })) },
      { inputs: { pct: 10, max_value: 20_000 }, result: withOffer(R, offer({ max_discount: { cap: 20_000, binding_orders: 0, qualifying_orders: 10 } })) },
    );
    expect(by("maxd")[0]).toMatchObject({ d: "chạm trần ở 3/10 đơn đủ điều kiện", tone: "down" });
    expect(by("maxd")[1]).toMatchObject({ d: "chưa đơn nào chạm trần", tone: "plain" });
    expect(by("maxd")[0]!.v).toContain("20,000 đ");
  });

  it("no max_discount: Không đặt without a max value; a fixed amount with one says it only works for a percent voucher", () => {
    const o = withOffer(R, offer({ max_discount: null }));
    const by = voucherCols({ inputs: { value: 5000 }, result: o }, { inputs: { value: 5000, max_value: 20_000 }, result: o });
    expect(by("maxd")[0]).toMatchObject({ v: "Không đặt", d: "" });
    expect(by("maxd")[1]!.d).toBe("chỉ có tác dụng với voucher %");
  });

  it("a result stored before offers shows — in the usage and max-discount rows", () => {
    const by = voucherCols({ inputs: { quantity: 10, per_user_limit: 1 }, result: R });
    expect(by("usage")[0]!.v).toBe("—");
    expect(by("maxd")[0]!.v).toBe("—");
    expect(by("peruser")[0]!.v).toBe("1 lượt/người");
  });

  it("only the offer labelled voucher is read, whatever its position", () => {
    const by = voucherCols({ inputs: { quantity: 20 }, result: withOffer(R, offer({ label: "flash_sale", expected_uses: 99 }), offer({ expected_uses: 4 })) });
    expect(by("usage")[0]!.v).toBe("Dùng 4 / 20 lượt");
  });

  it("a voucher_detail with other numbers is ignored", () => {
    const base = versionedVoucher();
    const detail = { days: 3, usage: { expected_uses: 99, used: 99, limit: 1, capped: true, headroom: 0 }, per_user: { limit: 9, status: "x", enforced: false }, max_discount: { value: 1, applies: true, pct_voucher: true, binding_orders: 9, qualifying_orders: 9, binding_share: 1 }, min_spend: { value: 1, qualifying_orders: 1, total_orders: 1 }, cost_per_used_order: 1, profit_per_order_after: 1 };
    const by = voucherCols({ inputs: { quantity: 10, per_user_limit: 1, pct: 10, max_value: 20_000 }, certain: { ...base.certain, voucher_detail: detail } as never, result: withOffer(R, offer({ max_discount: { cap: 20_000, binding_orders: 0, qualifying_orders: 10 } })) });
    expect(by("usage")[0]!.v).toBe("Dùng 6 / 10 lượt");
    expect(by("peruser")[0]!.v).toBe("1 lượt/người");
    expect(by("maxd")[0]!.d).toBe("chưa đơn nào chạm trần");
  });

  it("a title card has no money, floor or cap rows: its new title, the 120-character limit and ONE line saying why there is no estimate", () => {
    const card = titleCard();
    const rows = versionTable(card, card.versions!);
    expect(rows.find((r) => r.key === "cap")).toBeUndefined();
    expect(rows.find((r) => r.key === "floor")).toBeUndefined();
    expect(rows.map((r) => r.key).filter((k) => ["gmv", "exp", "chi", "orders", "bien", "be", "aov", "disc", "eff"].includes(k))).toEqual([]);
    expect(rows.every((r) => r.cells.every((c) => c.v !== "Không tính được"))).toBe(true);
    const limit = rows.find((r) => r.key === "limit")!;
    expect(limit.label).toBe("Giới hạn 120 ký tự");
    expect(limit.cells[0]!.v).toMatch(/^✓ \d+\/120 ký tự · không tốn chi phí$/);
    expect(rows.find((r) => r.key === "sure")).toBeUndefined();
  });
});
