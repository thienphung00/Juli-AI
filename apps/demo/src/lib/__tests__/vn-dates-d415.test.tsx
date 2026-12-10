import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { auditWhen } from "../../components/ops/audit-text";
import { OpsShopTeam } from "../../components/ops/ops-shop-team";
import { ConnectorSettings } from "../../components/connector/connector-settings";
import { absoluteVn } from "../../components/reviewer/sandbox-connection-card";
import { fmtWhen } from "../ops/format";
import { reviewerExpiryCopy } from "../reviewer/copy";
import { slashDate, vnDate, vnDateTime } from "../vn-format";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }), usePathname: () => "/ops" }));

/** D415: every shown date is dd/mm/yyyy in Vietnam time; with a time dd/mm/yyyy HH:mm, no seconds. */
const LATE_UTC = "2026-03-05T23:30:00Z"; // 06/03/2026 06:30 in Vietnam: the day rolls over
const NOON_UTC = "2026-03-05T07:05:09Z"; // 05/03/2026 14:05, seconds dropped

describe("D415 shared helpers", () => {
  it("vnDate / vnDateTime use Vietnam time, zero padding, no seconds", () => {
    expect(vnDate(LATE_UTC)).toBe("06/03/2026");
    expect(vnDateTime(LATE_UTC)).toBe("06/03/2026 06:30");
    expect(vnDateTime(NOON_UTC)).toBe("05/03/2026 14:05");
    expect(vnDateTime("2026-03-05T07:05:09")).toBe("05/03/2026 14:05"); // naive server stamp = UTC
    expect(vnDate(null)).toBe("—");
    expect(vnDateTime("nope")).toBe("—");
    expect(slashDate("2026-03-05")).toBe("05/03/2026");
  });
  it("absoluteVn, reviewerExpiryCopy, auditWhen, fmtWhen follow the form", () => {
    expect(absoluteVn(LATE_UTC)).toBe("06/03/2026 06:30");
    expect(reviewerExpiryCopy(LATE_UTC)).toBe("Hết hạn 06/03/2026");
    expect(auditWhen(LATE_UTC)).toBe("06/03/2026 06:30");
    expect(fmtWhen(LATE_UTC, new Date("2027-01-01T00:00:00Z"))).toBe("06/03/2026 06:30");
  });
});

describe("D415 screens", () => {
  it("Cài đặt › Connector shows the machine's last-seen and the receive time in dd/mm/yyyy HH:mm VN", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-03-06T02:00:00Z"));
    const fetchImpl = vi.fn(async (url: string) => {
      if (url === "/v1/ingest/tokens") {
        return new Response(JSON.stringify({ data: [{ id: "n1", client_label: "Máy A", last_used_at: null, last_seen_at: LATE_UTC, active: true, created_at: "2026-03-01T00:00:00Z" }] }), { status: 200 });
      }
      if (url === "/v1/ingest/shop-status") {
        return new Response(JSON.stringify({ platform: "shopee", datasets: [{ dataset: "shop_overview", last_ingest_at: LATE_UTC, last_period_end: "2026-03-05", drift: "ok" }] }), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });
    render(<ConnectorSettings auth={{ token: "t", shopId: "s1", fetchImpl: fetchImpl as unknown as typeof fetch }} shopName="X" />);
    const machine = await screen.findByTestId("connector-machine");
    expect(machine).toHaveTextContent("06/03/2026 06:30");
    const row = await screen.findByTestId("received-shop_overview");
    expect(row).toHaveTextContent("Nhận lúc 06/03/2026 06:30");
    expect(row).toHaveTextContent("05/03/2026");
    vi.useRealTimers();
  });

  it("Thành viên shop shows the join day in Vietnam time", () => {
    render(
      <OpsShopTeam
        api={{ invite: vi.fn() } as never}
        shopId="s1"
        shopName="X"
        invites={[]}
        canEdit={false}
        ownerText=""
        members={[{ user_id: "u-1", email: "an@x", added_at: LATE_UTC, added_via: "invite", implicit: false }] as never}
        onChanged={vi.fn()}
      />,
    );
    const rows = screen.getAllByTestId("ops-member-row");
    expect(within(rows[0]!).getByText(/Tham gia/)).toHaveTextContent("Tham gia 06/03/2026");
  });
});
