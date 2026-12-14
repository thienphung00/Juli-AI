"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { ConnectShopView } from "../../../components/connect-shop-view";
import { readReviewerRecord } from "../../../lib/reviewer/session";
import { readAuthSession, type AuthSession } from "../../../lib/supabase-auth";

/**
 * "Kết nối shop" — the centre of this slice (ADR-094 decision 3). Only
 * reachable with a real Supabase session; a visitor with none is sent back to
 * the landing honestly rather than shown a broken or fixture screen.
 */
export default function ConnectShopPage() {
  const [session, setSession] = useState<AuthSession | null | undefined>(
    undefined,
  );
  const [callbackReturn, setCallbackReturn] = useState<{
    connected: string | null;
    error: string | null;
  }>({ connected: null, error: null });

  useEffect(() => {
    const timer = window.setTimeout(() => {
      // P32-A: a partner trial account has no shop to connect — back to Trang chủ.
      if (readReviewerRecord() !== null) {
        window.location.replace("/");
        return;
      }
      // P4-isv-callback-return: the TikTok callback lands here with `?connected=` or
      // `?error=`. Read once, then drop it so a reload does not repeat it.
      const params = new URLSearchParams(window.location.search);
      if (params.has("connected") || params.has("error")) {
        setCallbackReturn({ connected: params.get("connected"), error: params.get("error") });
        window.history.replaceState(window.history.state, "", window.location.pathname);
      }
      setSession(readAuthSession());
    }, 0);

    return () => window.clearTimeout(timer);
  }, []);

  if (session === undefined) {
    return null;
  }

  if (session === null) {
    return (
      <section aria-labelledby="connect-shop-no-session-title" className="demo-placeholder">
        <p className="demo-kicker">Kết nối shop</p>
        <h1 id="connect-shop-no-session-title">Bạn chưa đăng nhập</h1>
        <p role="alert" aria-live="assertive">
          Bạn chưa đăng nhập (bằng Google hoặc email) nên chưa thể xem màn
          hình kết nối shop.
        </p>
        <Link className="demo-placeholder__recovery" href="/">
          Về trang chào mừng để đăng nhập
        </Link>
      </section>
    );
  }

  return (
    <ConnectShopView
      connectError={callbackReturn.error}
      connectedShopId={callbackReturn.connected}
      session={session}
    />
  );
}
