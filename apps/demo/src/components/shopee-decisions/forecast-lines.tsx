"use client";

import {
  METRIC_KEYS,
  actualText,
  dataThroughText,
  finalVerdict,
  measuredLabel,
  measuredWithText,
  metricView,
  type ActualBlock,
  type ForecastBlock,
  type MeasurementBlock,
  type MetricKey,
  isNoisy,
  marginActualText,
} from "../../lib/shopee-decisions/forecast-display";
import { METRIC_NAME, metricLabel } from "../../lib/metrics";
import { DASH, fmt } from "../../lib/shopee-analytics/format";
import type { AdsActualBlock, AdsActualKey } from "../../lib/shopee-decisions/measure-types";

/** F7.8: one amount per metric — headline "… dự kiến: X đ", grey "hiện tại: Y đ · −Z (−p %)". No range, no caption. */

export function MetricLines({ forecast, keys = METRIC_KEYS, days, testId = "fc", fallbackWhy }: { readonly forecast: ForecastBlock | null | undefined; readonly keys?: readonly MetricKey[]; readonly days?: number | null; readonly testId?: string; readonly fallbackWhy?: string | null }) {
  const why = forecast?.reason_text ?? fallbackWhy ?? null;
  return (
    <div className="fc" data-testid={testId}>
      {keys.map((k) => {
        const v = metricView(k, forecast?.metrics?.[k], { days: days ?? forecast?.days ?? null, why, noise: isNoisy(forecast, k) });
        return (
          <div className={`fc__row${k === "profit" ? " fc__row--main" : ""}`} data-testid={`${testId}-${k}`} key={k}>
            <div className="fc__head">
              <span className="fc__label">{v.label}</span>
              {": "}
              <b className={`fc__value${v.loss ? " sa-tone--down" : ""}`} data-testid={`${testId}-${k}-value`} title={v.why}>
                {v.value}
              </b>
            </div>
            {v.sub ? (
              <div className="fc__sub" data-testid={`${testId}-${k}-sub`}>
                {v.sub}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

/** "Số liệu đến dd/mm", once per list header or card detail. */
export function DataThrough({ iso, testId = "fc-through" }: { readonly iso: string | null | undefined; readonly testId?: string }) {
  const t = dataThroughText(iso);
  return t ? (
    <span className="fc__through" data-testid={testId}>
      {t}
    </span>
  ) : null;
}

/** Đo lường / Thực hiện: Thực tế per metric, "Đã đo k/N ngày", the final verdict and "đo chung với …". */
export function ActualLines({ actual, measurement, keys = METRIC_KEYS, testId = "ac", showVerdict = true }: { readonly actual?: ActualBlock | null; readonly measurement?: MeasurementBlock | null; readonly keys?: readonly MetricKey[]; readonly testId?: string; readonly showVerdict?: boolean }) {
  const a = actual ?? measurement?.actual ?? null;
  const label = measuredLabel(a, measurement?.label);
  const verdict = showVerdict ? finalVerdict(a) : null;
  const with_ = measuredWithText(measurement?.measured_with);
  return (
    <div className="fc fc--actual" data-testid={testId}>
      {keys.map((k) => (
        <div className="fc__row" data-testid={`${testId}-${k}`} key={k}>
          {actualText(k, a?.metrics?.[k])}
        </div>
      ))}
      <div className="fc__row" data-testid={`${testId}-margin_pct`}>
        {marginActualText(a?.metrics?.margin_pct)}
      </div>
      {label ? (
        <div className="fc__sub" data-testid={`${testId}-label`}>
          {label}
          {verdict ? (
            <>
              {" · "}
              <b data-testid={`${testId}-verdict`}>{verdict}</b>
            </>
          ) : null}
          {with_ ? <span data-testid={`${testId}-with`}>{` · ${with_}`}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

/** One metric as a table cell: the amount, then the grey "hiện tại: … · ±Δ (±%)" line. */
export function MetricCell({ forecast, metric, testId, fallbackWhy }: { readonly forecast: ForecastBlock | null | undefined; readonly metric: MetricKey; readonly testId?: string; readonly fallbackWhy?: string | null }) {
  const v = metricView(metric, forecast?.metrics?.[metric], { days: forecast?.days ?? null, why: forecast?.reason_text ?? fallbackWhy ?? null, noise: isNoisy(forecast, metric) });
  return (
    <>
      <b className={v.loss ? "sa-tone--down" : undefined} data-testid={testId} title={v.why}>
        {v.value}
      </b>
      {v.sub ? (
        <div className="fc__sub" data-testid={testId ? `${testId}-sub` : undefined}>
          {v.sub}
        </div>
      ) : null}
    </>
  );
}

/** B4: the figures of an applied ads card, in the ads result card's order; spend and ROAS carry
 * their registry names (b10-a1: spend = the dashboard's campaign spend, `cost_ads_campaign`). */
const ADS_ROWS: readonly (readonly [AdsActualKey, string])[] = [
  ["spend", metricLabel("cost_ads_campaign")],
  ["orders", "Đơn quảng cáo"],
  ["gmv", METRIC_NAME.gmv],
  ["cpa", "CPA"],
  ["roas", metricLabel("roas_direct")],
  ["profit", "Lợi nhuận sau quảng cáo"],
];

function adsAmount(key: AdsActualKey, n: number | null | undefined): string {
  if (typeof n !== "number" || !Number.isFinite(n)) return DASH;
  if (key === "roas") return fmt(n, 1);
  return key === "orders" ? `${fmt(Math.round(n), 0)} đơn` : `${fmt(Math.round(n), 0)} đ`;
}

/** Đo lường of an applied ads card (B4): "Chi phí: Thực tế X · dự kiến Y" per figure, then "Đã đo k/N ngày". A loss after ads reads red. No basis, no caption. */
export function AdsActualLines({ ads, testId = "ads" }: { readonly ads: AdsActualBlock; readonly testId?: string }) {
  const label = ads.label ?? (ads.days ? `Đã đo ${fmt(ads.days_measured, 0)}/${fmt(ads.days, 0)} ngày` : null);
  return (
    <div className="fc fc--actual" data-testid={testId}>
      {ADS_ROWS.map(([key, name]) => {
        const m = ads.metrics[key];
        const real = m?.thuc_te;
        const loss = key === "profit" && typeof real === "number" && Math.round(real) < 0;
        return (
          <div className="fc__row" data-testid={`${testId}-${key}`} key={key}>
            {name}: Thực tế <b className={loss ? "sa-tone--down" : undefined}>{adsAmount(key, real)}</b> · dự kiến {adsAmount(key, m?.du_kien)}
          </div>
        );
      })}
      {label ? (
        <div className="fc__sub" data-testid={`${testId}-label`}>
          {label}
        </div>
      ) : null}
    </div>
  );
}
