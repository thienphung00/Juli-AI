/** Chat gaps item 3: "Khoảng khác" hands the input a period that goes back as a window choice. */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import * as F from "../../../lib/juli/fixtures";
import { createMockJuliClient } from "../../../lib/juli/mock-client";
import { JuliChat } from "../juli-chat";

const props = { platform: "shopee" as const, templates: F.TEMPLATES, shopKey: "t" };
const WINDOW_CHOICE = [
  { type: "needs_choice", data: { item: "window", question_vi: "Kỳ nào?", options: [{ label_vi: "Khoảng khác", value: "other" }], pending: {} } },
  { type: "done", data: { stop_reasons: ["needs_choice"] } },
] as never;

describe("Khoảng khác", () => {
  beforeEach(() => window.sessionStorage.clear());

  it("the typed period goes back as a window choice, not a fresh question", async () => {
    const client = createMockJuliClient({ script: (r) => (r.choice ? [{ type: "done", data: { stop_reasons: [] } } as never] : WINDOW_CHOICE) });
    render(<JuliChat client={client} {...props} />);
    await userEvent.type(screen.getByRole("textbox"), "doanh thu tháng 10 và tháng 11{enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Khoảng khác" }));
    expect(screen.getByTestId("juli-period-for")).toHaveTextContent("doanh thu tháng 10 và tháng 11");
    await userEvent.type(screen.getByRole("textbox"), "01/11–15/11{enter}");
    expect(client.calls.ask.at(-1)).toMatchObject({ choice: { item: "window", value: "other" }, text: "01/11–15/11" });
    expect(screen.queryByTestId("juli-period-for")).toBeNull();
  });

  it("Bỏ cancels the handoff and the next line is a plain question", async () => {
    const client = createMockJuliClient({ script: () => WINDOW_CHOICE });
    render(<JuliChat client={client} {...props} />);
    await userEvent.type(screen.getByRole("textbox"), "doanh thu{enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Khoảng khác" }));
    await userEvent.click(screen.getByRole("button", { name: "Bỏ" }));
    await userEvent.type(screen.getByRole("textbox"), "câu khác{enter}");
    expect(client.calls.ask.at(-1)).toMatchObject({ text: "câu khác" });
    expect(client.calls.ask.at(-1)).not.toHaveProperty("choice");
  });
});
