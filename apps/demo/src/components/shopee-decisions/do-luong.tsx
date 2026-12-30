"use client";

import { useEffect } from "react";

import { useResource } from "../../lib/shopee-analytics/use-resource";
import { useReco } from "../../lib/shopee-decisions/context";
import type { MeasurementCard } from "../../lib/shopee-decisions/measure-types";
import { openChatWithCard } from "../../lib/shopee-decisions/chat-handoff";
import { buildOptimizePayload } from "../../lib/shopee-decisions/measure-lifecycle";
import { MeasureLists, MeasureRow } from "./measure-row";
import { NavLink, RecoState } from "./ui";

/**
 * Quyết định › Đo lường: per measuring / finished card the days measured, Thực tế against hiện tại per
 * metric (one amount, no range), the metric change and the final verdict, "đo chung với …" for a group; a finished card also gets the
 * one Tối ưu button (to the open Chat); closed cards sit in the closed list. Data comes through the host's RecoApi (seller, Ops, reviewer sample shop read-only).
 */

function Row({ c, name, readOnly }: { readonly c: MeasurementCard; readonly name: string | null; readonly readOnly: boolean }) {
  const host = useReco();
  const send = () => (host.openChat ?? ((p) => openChatWithCard(p, host.navigate)))(buildOptimizePayload(c, name));
  return <MeasureRow c={c} name={name} onOptimize={send} readOnly={readOnly} titleHref={host.href({ the: c.card_id })} link={(l) => <NavLink {...l} />} />;
}

export function DoLuongView({ onCount }: { readonly onCount?: (n: number) => void }) {
  const host = useReco();
  const readOnly = !!host.readOnly;
  const res = useResource(() => host.reco.measurements(), `${host.shopKey}|do-luong`);
  const names = useResource(async () => new Map((await (host.products?.() ?? Promise.resolve([]))).map((p) => [p.id, p.name])), `${host.shopKey}|product-names`); // a Map: never the |products array Đề xuất caches (live 2026-12-29)
  const count = res.status === "ready" ? res.data.cards.length : null;
  useEffect(() => {
    if (count !== null) onCount?.(count);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [count]);
  return (
    <RecoState resource={res}>
      {(data) => {
        const row = (c: MeasurementCard) => <Row c={c} key={c.card_id} name={(names.status === "ready" && c.product_id ? names.data.get(c.product_id) : null) ?? null} readOnly={readOnly} />;
        return <MeasureLists cards={data.cards} row={row} />;
      }}
    </RecoState>
  );
}
