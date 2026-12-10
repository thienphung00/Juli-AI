import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import * as F from "../../../lib/juli/fixtures";
import { createMockJuliClient } from "../../../lib/juli/mock-client";
import { openChatWithCard, takePendingCard } from "../../../lib/shopee-decisions/chat-handoff";
import { buildOptimizePayload } from "../../../lib/shopee-decisions/measure-lifecycle";
import { base } from "../../../lib/shopee-decisions/__tests__/measure-lifecycle-fixtures";
import { JuliChat } from "../juli-chat";

const props = { platform: "shopee" as const, templates: F.TEMPLATES, shopKey: "t" };
const payload = buildOptimizePayload(base({ card_id: "h1", title: "Voucher giảm 5 %" }), null);

afterEach(() => {
  window.sessionStorage.clear();
});

describe("Chat takes a card sent from Đo lường", () => {
  it("attaches the waiting card on mount", async () => {
    openChatWithCard(payload, () => undefined);
    const client = createMockJuliClient();
    render(<JuliChat client={client} {...props} />);
    await waitFor(() => expect(client.calls.ask).toHaveLength(1));
    expect(JSON.stringify(client.calls.ask[0])).toContain("Voucher giảm 5 %");
    expect(takePendingCard()).toBeNull();
  });

  it("asks nothing when no card waits", () => {
    const client = createMockJuliClient();
    render(<JuliChat client={client} {...props} />);
    expect(screen.getByRole("textbox")).toBeInTheDocument();
    expect(client.calls.ask).toHaveLength(0);
  });

  it("a read-only chat discards the waiting card, so no later chat attaches it", () => {
    openChatWithCard(payload, () => undefined);
    const client = createMockJuliClient();
    const { unmount } = render(<JuliChat client={client} readOnly {...props} />);
    expect(client.calls.ask).toHaveLength(0);
    unmount();
    expect(takePendingCard()).toBeNull();
  });
});
