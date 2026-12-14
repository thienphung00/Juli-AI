import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ConnectShopPage from "../app/auth/connect-shop/page";
import { CONNECT_RETURN_ERROR_COPY } from "../components/connect-shop-view";
import { clearAuthSession, storeAuthSession } from "../lib/supabase-auth";

const VALID_JWT =
  "eyJhbGciOiJIUzI1NiJ9." +
  "eyJzdWIiOiJ1MSIsImVtYWlsIjoic2VsbGVyQGV4YW1wbGUuY29tIn0." +
  "sig";

describe("Connect-shop route", () => {
  beforeEach(() => {
    clearAuthSession();
  });

  it("sends a visitor with no stored session back to the landing, honestly", async () => {
    render(<ConnectShopPage />);

    expect(await screen.findByRole("alert")).toHaveTextContent(/chưa đăng nhập/i);
    expect(screen.getByRole("link", { name: /trang chào mừng|đăng nhập/i })).toHaveAttribute(
      "href",
      "/",
    );
  });

  it("renders the connect-shop screen for a real signed-in session", async () => {
    storeAuthSession({
      accessToken: VALID_JWT,
      refreshToken: "r-1",
      expiresIn: 3600,
      tokenType: "bearer",
    });

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [],
    } as Response);

    render(<ConnectShopPage />);

    expect(
      await screen.findByRole("heading", { name: "Kết nối shop" }),
    ).toBeInTheDocument();

    // The heading is the loading state. The shop list fetch starts in the
    // following effect, which CI can still be waiting to run.
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    const [, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBe(
      `Bearer ${VALID_JWT}`,
    );
    fetchSpy.mockRestore();
  });

  it("reads the callback's error code, shows its message and clears the query string (P4-isv-callback-return)", async () => {
    storeAuthSession({
      accessToken: VALID_JWT,
      refreshToken: "r-1",
      expiresIn: 3600,
      tokenType: "bearer",
    });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [],
    } as Response);
    window.history.replaceState(null, "", "/auth/connect-shop?error=shop_claimed");

    render(<ConnectShopPage />);

    expect(await screen.findByTestId("connect-return-error")).toHaveTextContent(
      CONNECT_RETURN_ERROR_COPY.shop_claimed,
    );
    expect(window.location.pathname).toBe("/auth/connect-shop");
    expect(window.location.search).toBe("");
    fetchSpy.mockRestore();
  });
});
