import type { OptimizePayload } from "./measure-lifecycle";

/**
 * "Tối ưu" → the Juli Chat. A mounted chat listens and receives the card at once (the chat that is
 * open now); with no chat mounted the card waits in sessionStorage and the app goes to /juli, where
 * the chat takes it on mount. One path, used by every card that is sent to Chat.
 */

const KEY = "juli_pending_card";
const listeners = new Set<(p: OptimizePayload) => void>();

export function subscribeChatCard(fn: (p: OptimizePayload) => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function isPayload(v: unknown): v is OptimizePayload {
  if (typeof v !== "object" || v === null) return false;
  const o = v as Record<string, unknown>;
  const str = (x: unknown) => typeof x === "string";
  const strOrNull = (x: unknown) => x === null || typeof x === "string";
  return str(o.card_id) && str(o.kind) && str(o.title) && strOrNull(o.code) && strOrNull(o.product_id) && strOrNull(o.product_name) && strOrNull(o.verdict) && (o.expected_lift === null || typeof o.expected_lift === "number") && Array.isArray(o.figures);
}

export function takePendingCard(): OptimizePayload | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    if (!raw) return null;
    window.sessionStorage.removeItem(KEY);
    const parsed: unknown = JSON.parse(raw);
    return isPayload(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function openChatWithCard(payload: OptimizePayload, navigate?: (href: string) => void): void {
  if (listeners.size > 0) {
    listeners.forEach((fn) => fn(payload));
    return;
  }
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(payload));
  } catch {
    /* storage off: the chat opens empty */
  }
  if (navigate) navigate("/juli");
  else window.location.assign("/juli");
}
