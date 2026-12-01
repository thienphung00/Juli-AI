"use client";

import { useEffect, useState } from "react";

import { AcceptInvite } from "../../components/accept-invite";
import { readReviewerRecord } from "../../lib/reviewer/session";

/** /nhan-shop#<token> — the e-mailed link keeps the token in the fragment (never sent to a server). */
export default function AcceptInvitePage() {
  const [token, setToken] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      // batch-1201 (#180): accepting a shop invite is closed to a partner trial account.
      if (readReviewerRecord() !== null) {
        window.location.replace("/");
        return;
      }
      setToken(window.location.hash.replace(/^#/, "") || null);
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);
  if (token === undefined) return null;
  return <AcceptInvite inviteToken={token} />;
}
