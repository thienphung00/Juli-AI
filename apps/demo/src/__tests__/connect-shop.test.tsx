import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CONNECT_RETURN_ERROR_COPY, ConnectShopView } from "../components/connect-shop-view";
import { readActiveShop } from "../lib/shop-session";
import { ShopsFetchError } from "../lib/shops-client";

const VALID_JWT =
  "eyJhbGciOiJIUzI1NiJ9." +
  "eyJzdWIiOiJ1MSIsImVtYWlsIjoic2VsbGVyQGV4YW1wbGUuY29tIn0." +
  "sig";

const session = {
  accessToken: VALID_JWT,
  refreshToken: "r-1",
  expiresIn: 3600,
  tokenType: "bearer",
};

describe("ConnectShopView", () => {
  it("shows an honest loading state while the shop list is in flight", () => {
    render(
      <ConnectShopView
        loadShops={() => new Promise(() => {})}
        session={session}
      />,
    );

    expect(
      screen.getByRole("status", { name: "Đang kiểm tra tài khoản" }),
    ).toBeInTheDocument();
  });

  it("greets the signed-in user by the email decoded from their real session, and every call it makes carries a bearer token", async () => {
    const loadShops = vi.fn().mockResolvedValue([]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText(/seller@example\.com/)).toBeInTheDocument();
    });

    expect(loadShops).toHaveBeenCalledWith(VALID_JWT);
  });

  it("offers a LIVE connect control to a seller with zero connected shops (issue #1970)", async () => {
    // Until #1970 this control was `aria-disabled` with an `onClick` that called
    // preventDefault, beside a disclaimer saying it did nothing — honest, but it
    // meant a signed-in seller could not connect a shop at all. The route it now
    // calls, `GET /v1/auth/tiktok/start`, returned 404 in production.
    const loadShops = vi.fn().mockResolvedValue([]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText(/chưa kết nối/i)).toBeInTheDocument();
    });

    const cta = screen.getByTestId("connect-tiktok-shop-cta");
    expect(cta).not.toHaveAttribute("aria-disabled");
    expect(cta).toBeEnabled();
  });

  it("sends the seller to the authorize URL the SERVER signed, never one it built itself (issue #1970)", async () => {
    const user = userEvent.setup();
    const authorizeUrl =
      "https://services.tiktokshop.com/open/authorize?app_key=k&state=signed.sig";
    const startConnect = vi
      .fn()
      .mockResolvedValue({ authorize_url: authorizeUrl, state_expires_in: 600 });
    const navigate = vi.fn();

    render(
      <ConnectShopView
        loadShops={vi.fn().mockResolvedValue([])}
        navigate={navigate}
        session={session}
        startConnect={startConnect}
      />,
    );

    await user.click(await screen.findByTestId("connect-tiktok-shop-cta"));

    // The bearer token is what proves who is connecting; the signed state the
    // backend mints from it is what binds the shop to them.
    expect(startConnect).toHaveBeenCalledWith(VALID_JWT);
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith(authorizeUrl);
    });
  });

  it("keeps the seller on the page with an honest retry when the start call fails (issue #1970)", async () => {
    const user = userEvent.setup();
    const navigate = vi.fn();

    render(
      <ConnectShopView
        loadShops={vi.fn().mockResolvedValue([])}
        navigate={navigate}
        session={session}
        startConnect={vi.fn().mockRejectedValue(new Error("503"))}
      />,
    );

    await user.click(await screen.findByTestId("connect-tiktok-shop-cta"));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Không thể bắt đầu kết nối TikTok/i,
    );
    // Never a client-built fallback URL: only a server-signed state is bindable.
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByTestId("connect-tiktok-shop-cta")).toBeEnabled();
  });

  it("shows the single connected shop without implying any further live wiring", async () => {
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
    ]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText("Cửa hàng của Lan")).toBeInTheDocument();
    });
  });

  it("lets a seller with more than one shop tell which shop they are acting as", async () => {
    const user = userEvent.setup();
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
      { id: "shop-2", shop_name: "Shop Minh Anh", tiktok_shop_id: "tt-2", is_active: true },
    ]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText("Shop Minh Anh")).toBeInTheDocument();
    });

    const picker = screen.getByRole("radiogroup", { name: /shop/i });
    const options = within(picker).getAllByRole("radio");
    expect(options).toHaveLength(2);
    expect(options[0]).toBeChecked();

    await user.click(options[1]);

    expect(document.querySelector(".connect-shop__active-shop")).toHaveTextContent(
      "Bạn đang thao tác trên: Shop Minh Anh",
    );
  });

  it("persists the default (first) shop as the acting shop the moment the list loads (issue #1909)", async () => {
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
      { id: "shop-2", shop_name: "Shop Minh Anh", tiktok_shop_id: "tt-2", is_active: true },
    ]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText("Shop Minh Anh")).toBeInTheDocument();
    });

    expect(readActiveShop()).toEqual({ id: "shop-1", name: "Cửa hàng của Lan" });
  });

  it("persists the newly selected shop so signed-in surfaces send its id as X-Shop-Id (issue #1909)", async () => {
    const user = userEvent.setup();
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
      { id: "shop-2", shop_name: "Shop Minh Anh", tiktok_shop_id: "tt-2", is_active: true },
    ]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByText("Shop Minh Anh")).toBeInTheDocument();
    });

    const picker = screen.getByRole("radiogroup", { name: /shop/i });
    await user.click(within(picker).getAllByRole("radio")[1]);

    expect(readActiveShop()).toEqual({ id: "shop-2", name: "Shop Minh Anh" });
  });

  it("carries no explanatory sentence about sample data (no-explanations rule, B-connect-text 30/11)", async () => {
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
    ]);

    const { container } = render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Đi tới Quyết định" })).toBeInTheDocument();
    });
    expect(container).not.toHaveTextContent(/dữ liệu mẫu/i);
    expect(container).not.toHaveTextContent(/thay đổi shop thật/i);
    expect(container.querySelector(".connect-shop__disclaimer")).toBeNull();
  });

  it("offers a real path onward to Decisions once a shop is selected (issue #1909)", async () => {
    const loadShops = vi.fn().mockResolvedValue([
      { id: "shop-1", shop_name: "Cửa hàng của Lan", tiktok_shop_id: "tt-1", is_active: true },
    ]);

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Đi tới Quyết định" })).toHaveAttribute(
        "href",
        "/decisions",
      );
    });
  });

  it("renders the documented 401 known gap honestly, never a silent fixture fallback", async () => {
    const loadShops = vi
      .fn()
      .mockRejectedValue(new ShopsFetchError(401, "User not found"));

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/401/);
    expect(alert).not.toHaveTextContent(/Cửa hàng của Lan/);
  });

  it("renders a network-failure error honestly rather than a fixture", async () => {
    const loadShops = vi.fn().mockRejectedValue(new TypeError("network down"));

    render(<ConnectShopView loadShops={loadShops} session={session} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toBeInTheDocument();
  });
});

// P4-isv-callback-return: the TikTok callback sends the seller back here with
// `?connected=<shop id>` or `?error=<code>` (the page reads the query string).
describe("ConnectShopView after the TikTok callback", () => {
  const shops = [
    { id: "shop-1", shop_name: "Cửa hàng A", tiktok_shop_id: "t1", is_active: true },
    { id: "shop-2", shop_name: "Cửa hàng B", tiktok_shop_id: "t2", is_active: true },
  ];

  it.each([
    ["shop_claimed", CONNECT_RETURN_ERROR_COPY.shop_claimed],
    ["exchange_failed", CONNECT_RETURN_ERROR_COPY.exchange_failed],
    ["state_invalid", CONNECT_RETURN_ERROR_COPY.state_invalid],
    ["missing_code", CONNECT_RETURN_ERROR_COPY.missing_code],
    ["unavailable", CONNECT_RETURN_ERROR_COPY.unavailable],
  ])("shows the short Vietnamese message for %s", async (code, copy) => {
    render(
      <ConnectShopView
        connectError={code}
        loadShops={vi.fn().mockResolvedValue([])}
        session={session}
      />,
    );

    expect(await screen.findByTestId("connect-return-error")).toHaveTextContent(copy);
    expect(copy.length).toBeGreaterThan(0);
    // The connect control stays on the page: the seller can try again at once.
    expect(await screen.findByTestId("connect-tiktok-shop-cta")).toBeEnabled();
  });

  it.each([[null], [""], ["<script>x</script>"], ["toString"]])(
    "shows no message without a known code (%s)",
    async (code) => {
      render(
        <ConnectShopView
          connectError={code}
          loadShops={vi.fn().mockResolvedValue([])}
          session={session}
        />,
      );

      await screen.findByTestId("connect-tiktok-shop-cta");
      expect(screen.queryByTestId("connect-return-error")).toBeNull();
      expect(screen.queryByText(/script/)).toBeNull();
    },
  );

  it("selects the newly connected shop and opens Tổng quan", async () => {
    const openPage = vi.fn();

    render(
      <ConnectShopView
        connectedShopId="shop-2"
        loadShops={vi.fn().mockResolvedValue(shops)}
        openPage={openPage}
        session={session}
      />,
    );

    await waitFor(() => expect(openPage).toHaveBeenCalledWith("/tong-quan"));
    expect(openPage).toHaveBeenCalledTimes(1);
    expect(readActiveShop()).toEqual({ id: "shop-2", name: "Cửa hàng B" });
  });

  it("never selects a shop id that is not one of the seller's own", async () => {
    const openPage = vi.fn();

    render(
      <ConnectShopView
        connectedShopId="someone-elses-shop"
        loadShops={vi.fn().mockResolvedValue(shops)}
        openPage={openPage}
        session={session}
      />,
    );

    await screen.findByText(/Bạn đang thao tác trên/);
    expect(openPage).not.toHaveBeenCalled();
    expect(readActiveShop()).toEqual({ id: "shop-1", name: "Cửa hàng A" });
  });
});
