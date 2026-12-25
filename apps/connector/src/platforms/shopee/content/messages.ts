// The origin check for page → content-script messages (pure, unit-tested).

export interface MessageLike {
  source: unknown;
  origin: string;
  data: unknown;
}

// 0.3.23 (G14): "fill-saved" (the hook saw the person's save answer with the new voucher / combo
// id) was missing here, so the content script never relayed it.
// R0-password-modal-wait (Q169): "reader-waiting" (the page waits on the password re-check modal).
// SCA-C1 (0.3.53): "advisor-result" (one Quân Sư Bán Hàng read's answer).
const KINDS = new Set(["capture", "sync-result", "backfill-result", "reader-result", "reader-waiting", "fill-saved", "advisor-result"]);

/** Only messages this very window posted, from Seller Centre, on our channel. */
export function isPageMessage(
  event: MessageLike,
  self: unknown,
  expectedOrigin: string,
  channel: string,
): boolean {
  if (event.source !== self || event.origin !== expectedOrigin) return false;
  const data = event.data as { channel?: unknown; kind?: unknown } | null;
  return (
    typeof data === "object" &&
    data !== null &&
    data.channel === channel &&
    typeof data.kind === "string" &&
    KINDS.has(data.kind)
  );
}

/**
 * Market search page (https://shopee.vn/search): only the hook's one answer kind, from that
 * origin, on the market channel. The Seller Centre `isPageMessage` is not used there.
 */
export function isMarketMessage(event: MessageLike, self: unknown, expectedOrigin: string, channel: string): boolean {
  if (event.source !== self || event.origin !== expectedOrigin) return false;
  const data = event.data as { channel?: unknown; kind?: unknown } | null;
  return typeof data === "object" && data !== null && data.channel === channel && data.kind === "market-answer";
}
