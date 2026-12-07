"use client";

import { useState, type ReactNode } from "react";

import { ShopeeApiError } from "../../../lib/shopee-analytics/client";
import type { BuilderVersion } from "../../../lib/shopee-decisions/builder-api";
import { useRecoMaybe } from "../../../lib/shopee-decisions/context";
import type { Breach } from "../../../lib/shopee-decisions/types";
import { breachWarnLines } from "../../../lib/shopee-decisions/versions";
import { BreachDialog } from "../versions";
import { errorText } from "../ui";

/** Owner 2026-12-07: a Combo row or a KOL setup goes to Kế hoạch as one card, like the ads tab. */
export const PLAN_DAYS = 30;

type Pending = { readonly key: string; readonly spec: BuilderVersion; readonly breaches: readonly Breach[] };

export function usePlanSave(testid: string) {
  const host = useRecoMaybe();
  const builder = host?.builder;
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Readonly<Record<string, string>>>({});
  const [error, setError] = useState<string | null>(null);
  const [warn, setWarn] = useState<Pending | null>(null);

  const send = async (key: string, spec: BuilderVersion, ack: boolean) => {
    if (!builder) return;
    setBusy(true);
    setError(null);
    try {
      const out = await builder.group({ versions: [spec], members: [0], days: PLAN_DAYS, acknowledgeBreaches: ack });
      setDone((d) => ({ ...d, [key]: `Đã thêm vào Kế hoạch (${out.saved.map((c) => c.code ?? c.id).join(", ")}). Chưa thực hiện gì.` }));
      setWarn(null);
    } catch (e) {
      if (e instanceof ShopeeApiError && e.code === "reco_breach_not_acknowledged" && Array.isArray(e.detail?.["breaches"])) setWarn({ key, spec, breaches: e.detail["breaches"] as Breach[] });
      else setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  /** The button for one row; nothing without a host builder (the screen is read-only there). */
  const button = (key: string, spec: BuilderVersion | null | undefined): ReactNode =>
    builder ? (
      <span className="sd-actions">
        <button className="sa-btn sa-btn--s sa-btn--primary" data-testid={`${testid}-plan-${key}`} disabled={busy || host?.readOnly || !spec || key in done} onClick={() => spec && void send(key, spec, false)} type="button">
          Thêm vào kế hoạch
        </button>
        {done[key] ? (
          <span className="sa-hint" data-testid={`${testid}-done-${key}`} role="status">
            {done[key]}
          </span>
        ) : null}
      </span>
    ) : null;

  const footer: ReactNode = (
    <>
      {error ? (
        <p className="sd-error" role="alert">
          {error}
        </p>
      ) : null}
      <BreachDialog
        busy={busy}
        closing="Bạn vẫn có thể tiếp tục. Juli ghi lại rằng bạn đã xác nhận, kèm giờ."
        lines={warn ? breachWarnLines(warn.breaches as Breach[]) : []}
        onBack={() => setWarn(null)}
        onGo={() => warn && void send(warn.key, warn.spec, true)}
        open={warn !== null}
        sheet={false}
        title="Tiếp tục dù chạm trần chi?"
      />
    </>
  );

  return { button, footer };
}
