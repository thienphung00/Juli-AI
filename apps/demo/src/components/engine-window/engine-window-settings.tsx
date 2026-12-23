"use client";

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";

import { fetchShopRules, putShopRule, type AuthedOptions } from "../../lib/quyet-dinh/api-client";
import { QdApiError } from "../../lib/quyet-dinh/client-types";
import type { ShopRules } from "../../lib/quyet-dinh/types";
import { AppPageHeader } from "../app-shell/page-header";
import { RULE_ERROR_COPY } from "../quyet-dinh/rules-editor";

export const ENGINE_WINDOW_TAB_LABEL = "Cửa sổ phân tích";

export const ENGINE_WINDOW_CHOICES = [7, 30, 90] as const;
export type EngineWindowDays = (typeof ENGINE_WINDOW_CHOICES)[number];
const DEFAULT_DAYS: EngineWindowDays = 7;

function savedDays(rules: ShopRules): EngineWindowDays {
  const value = rules.engine_window?.value;
  return ENGINE_WINDOW_CHOICES.find((n) => n === value) ?? DEFAULT_DAYS;
}

function failure(error: unknown): string {
  if (error instanceof QdApiError) {
    if (error.status === 422) return RULE_ERROR_COPY.engine_window;
    return "Chưa lưu được. Vui lòng thử lại.";
  }
  return "Không thể kết nối. Vui lòng kiểm tra mạng và thử lại.";
}

/** `/settings › Cửa sổ phân tích` (ETL-B7): the days the engine judges, 7 / 30 / 90, per shop, both platforms. */
export function EngineWindowSettings({
  auth,
  shopName,
  tabs,
  fetchRules = fetchShopRules,
  putRule = putShopRule,
}: {
  readonly auth: AuthedOptions;
  readonly shopName: string;
  readonly tabs?: ReactNode;
  readonly fetchRules?: typeof fetchShopRules;
  readonly putRule?: typeof putShopRule;
}) {
  const options = useMemo(() => ({ token: auth.token, shopId: auth.shopId, fetchImpl: auth.fetchImpl }), [auth]);
  const [rules, setRules] = useState<ShopRules | "loading" | "error">("loading");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(
    () =>
      fetchRules(options)
        .then(setRules)
        .catch(() => setRules("error")),
    [fetchRules, options],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const choose = async (days: EngineWindowDays) => {
    setBusy(true);
    setError(null);
    try {
      await putRule(options, "engine_window", days, "seller", null);
      await load();
    } catch (caught) {
      setError(failure(caught));
    } finally {
      setBusy(false);
    }
  };

  const current = typeof rules === "string" ? null : savedDays(rules);
  return (
    <section aria-labelledby="engine-window-title" className="qd-page">
      <AppPageHeader eyebrow="Cài đặt › Cửa sổ phân tích" title={<>{ENGINE_WINDOW_TAB_LABEL} <span className="sx-shop">{shopName}</span></>} titleId="engine-window-title" />
      {tabs}
      {rules === "loading" ? (
        <p role="status">Đang tải…</p>
      ) : rules === "error" ? (
        <p className="qd-error" role="alert">
          Không tải được cài đặt của shop. Vui lòng thử lại.
        </p>
      ) : (
        <>
          <div aria-label={ENGINE_WINDOW_TAB_LABEL} className="kh-win__opts" role="radiogroup">
            {ENGINE_WINDOW_CHOICES.map((n) => (
              <button
                aria-checked={current === n}
                className={`kh-opt ${current === n ? "kh-opt--on" : ""}`}
                disabled={busy}
                key={n}
                onClick={() => void choose(n)}
                role="radio"
                type="button"
              >
                <b>{n} ngày</b>
              </button>
            ))}
          </div>
          {error ? (
            <p className="qd-error" role="alert">
              {error}
            </p>
          ) : null}
        </>
      )}
    </section>
  );
}
