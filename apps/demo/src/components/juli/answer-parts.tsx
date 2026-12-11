"use client";

import { useState } from "react";
import type {
  JuliChoiceOption,
  JuliDataAnswerData,
  JuliDataRow,
  JuliDelta,
  JuliLabelData,
  JuliMetaData,
  JuliNeedsChoiceData,
  JuliPathStep,
  JuliTemplate,
  JuliUnsupportedData,
} from "@juli/contracts";

import { juliHref } from "../../lib/juli/links";
import { Delta } from "./delta";

export type JuliPlatform = "shopee" | "tiktok";

/** U4b: the path row, one link per step. Vertical list on mobile (CSS). */
export function PathRow({ steps, platform }: { readonly steps: readonly JuliPathStep[]; readonly platform: JuliPlatform }) {
  return (
    <nav aria-label="Đường phân tích" className="juli-path">
      <ol>
        {steps.map((step, i) => (
          <li key={`${step.label_vi}-${i}`}>
            <a className="juli-pill" href={juliHref(step.link, platform)}>
              <span>{step.label_vi}</span>
              {step.delta ? <Delta delta={step.delta} /> : step.value_vi ? <span className="juli-num">· {step.value_vi}</span> : null}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** U4c: a stop label, never a paragraph. */
export function StopLabel({ label }: { readonly label: JuliLabelData }) {
  return (
    <div className="juli-label-wrap">
      <span className={`juli-label juli-label--${label.stop_reason}`} data-reason={label.stop_reason}>
        {label.text_vi}
      </span>
      {label.detail_vi ? (
        <div className="juli-label-detail">
          {label.detail_vi.split("\n").map((line) => (
            <span key={line}>{line}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

const MAX_BAR_POINTS = 60;

function DailyBars({ data }: { readonly data: JuliDataAnswerData }) {
  const [table, setTable] = useState(false);
  const [picked, setPicked] = useState<number | null>(null);
  const series = (data.series ?? []).slice(0, MAX_BAR_POINTS);
  const max = Math.max(1, ...series.map((p) => p.value));
  const top = series.reduce<(typeof series)[number] | null>((best, p) => (!p.missing && (!best || p.value > best.value) ? p : best), null);
  return (
    <div className="juli-daily">
      {table ? (
        <div className="juli-table-scroll">
          <table className="juli-table">
            <thead>
              <tr>
                <th scope="col">Ngày</th>
                <th scope="col" className="juli-right">
                  {data.title_vi}
                </th>
              </tr>
            </thead>
            <tbody>
              {series.map((p) => (
                <tr key={p.label_vi}>
                  <td>{p.label_vi}</td>
                  <td className="juli-num juli-right">{p.missing ? "thiếu dữ liệu" : p.value_vi}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="juli-bars" role="group" aria-label={`${data.title_vi} ${data.window_vi}`}>
          {series.map((p, i) => (
            <button
              key={p.label_vi}
              type="button"
              className="juli-bar"
              aria-label={`${p.label_vi}: ${p.missing ? "thiếu dữ liệu" : p.value_vi}`}
              aria-pressed={picked === i}
              title={`${p.label_vi}: ${p.value_vi}`}
              onClick={() => setPicked(picked === i ? null : i)}
            >
              <i
                className={p.missing ? "juli-bar__fill juli-bar__fill--missing" : "juli-bar__fill"}
                style={{ height: p.missing ? "2px" : `${Math.max(2, Math.round((p.value / max) * 100))}%` }}
              />
              <span>{p.label_vi}</span>
            </button>
          ))}
        </div>
      )}
      <div className="juli-daily__foot">
        <span className="juli-num" aria-live="polite">
          {picked !== null && series[picked]
            ? `${series[picked]!.label_vi} · ${series[picked]!.missing ? "thiếu dữ liệu" : series[picked]!.value_vi}`
            : top
              ? `Cao nhất ${top.label_vi} · ${top.value_vi}`
              : ""}
        </span>
        <button type="button" className="juli-link-button" onClick={() => setTable((v) => !v)}>
          {table ? "Xem biểu đồ" : "Xem bảng"}
        </button>
      </div>
    </div>
  );
}

/**
 * #110 rule 2: the answer's period, data day and sale days, once, in one small line on top.
 * Each part is its own span so the line wraps between parts, never inside a date range.
 */
export function MetaLine({ meta }: { readonly meta: JuliMetaData }) {
  // a moved baseline: the real day count of this window, and (when no sale line says it) why the previous one moved
  const moved = meta.baseline_moved === true;
  const days = moved && typeof meta.window_days === "number" ? `${meta.window_days} ngày` : undefined;
  const movedNote = moved && !meta.sale_vi ? "Kỳ trước đã dời vì có ngày sale" : undefined;
  const parts = [meta.window_vi, days, meta.fresh_vi, meta.sale_vi, movedNote].filter((p): p is string => typeof p === "string" && p.length > 0);
  if (parts.length === 0) return null;
  return (
    <p className="juli-meta">
      {parts.map((p, i) => (
        <span key={p}>
          {i > 0 ? <span aria-hidden="true"> · </span> : null}
          <span>{p}</span>
        </span>
      ))}
    </p>
  );
}

/** #110 rule 5: at most three number tiles (label, value, one comparison line). */
export function Tiles({ tiles }: { readonly tiles: readonly JuliDataAnswerData[] }) {
  return (
    <div className="juli-tiles" role="group" aria-label="Số liệu chính">
      {tiles.slice(0, 3).map((t, i) => {
        const compare = t.compare_vi ?? (t.delta && t.delta.text_vi !== "–" ? t.delta.text_vi : null);
        return (
          <section key={`${t.title_vi}-${i}`} className="juli-tile" aria-label={t.title_vi}>
            <span className="juli-tile__label">{t.title_vi}</span>
            <span className="juli-kpi juli-num">{t.value}</span>
            {compare ? (
              t.delta && t.delta.dir !== "flat" ? (
                <span className="juli-tile__compare">
                  <Delta delta={{ dir: t.delta.dir, text_vi: compare }} />
                </span>
              ) : (
                <span className="juli-tile__compare">{compare}</span>
              )
            ) : null}
          </section>
        );
      })}
    </div>
  );
}

/** #110 rule 6: a list is a table, its numbers right-aligned. */
function RowsTable({
  data,
  platform,
  first,
  ranked,
}: {
  readonly data: JuliDataAnswerData;
  readonly platform: JuliPlatform;
  readonly first: string;
  readonly ranked: boolean;
}) {
  return (
    <div className="juli-table-scroll">
      <table className="juli-table">
        <caption className="juli-table__caption">{data.title_vi}</caption>
        <thead>
          <tr>
            {ranked ? (
              <th scope="col" className="juli-right">
                #
              </th>
            ) : null}
            <th scope="col">{first}</th>
            <th scope="col" className="juli-right">
              Số liệu
            </th>
          </tr>
        </thead>
        <tbody>
          {(data.rows ?? []).map((row, i) => (
            <tr key={`${row.label_vi}-${i}`}>
              {ranked ? <td className="juli-num juli-right">{i + 1}</td> : null}
              <td>
                {row.link ? <a href={juliHref(row.link, platform)}>{row.label_vi}</a> : row.label_vi}
                {row.detail_vi ? <span className="juli-top__detail">{row.detail_vi}</span> : null}
              </td>
              <td className="juli-num juli-right">{row.value_vi}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One cell of a several-metric row (backend `analytics_agent.traffic_table`). */
interface GridCell {
  readonly label_vi: string;
  readonly value_vi: string;
  readonly before_vi?: string;
  readonly delta?: JuliDelta;
}

interface Grid {
  readonly columns: readonly string[];
  readonly rows: readonly { readonly row: JuliDataRow; readonly cells: readonly GridCell[] }[];
  readonly notes: readonly string[];
}

/** A metric list whose rows carry one cell per column (the traffic table), or null. */
export function gridOf(data: JuliDataAnswerData): Grid | null {
  const raw = data as unknown as { columns?: unknown; notes_vi?: unknown };
  if (!Array.isArray(raw.columns) || !data.rows?.length) return null;
  const rows = data.rows.map((row) => ({ row, cells: (row as unknown as { cells?: unknown }).cells }));
  if (!rows.every((r) => Array.isArray(r.cells))) return null;
  return {
    columns: raw.columns.filter((c): c is string => typeof c === "string"),
    rows: rows.map((r) => ({ row: r.row, cells: r.cells as GridCell[] })),
    notes: Array.isArray(raw.notes_vi) ? raw.notes_vi.filter((n): n is string => typeof n === "string") : [],
  };
}

function GridTable({ data, grid, platform }: { readonly data: JuliDataAnswerData; readonly grid: Grid; readonly platform: JuliPlatform }) {
  return (
    <>
      <div className="juli-table-scroll">
        <table className="juli-table">
          <caption className="juli-table__caption">{data.title_vi}</caption>
          <thead>
            <tr>
              <th scope="col">Sản phẩm</th>
              {grid.columns.map((c) => (
                <th key={c} scope="col" className="juli-right">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {grid.rows.map(({ row, cells }, i) => (
              <tr key={`${row.label_vi}-${i}`}>
                <td>{row.link ? <a href={juliHref(row.link, platform)}>{row.label_vi}</a> : row.label_vi}</td>
                {cells.map((c) => (
                  <td key={c.label_vi} className="juli-num juli-right">
                    {c.value_vi}
                    {c.before_vi ? <span className="juli-top__detail">kỳ trước {c.before_vi}</span> : null}
                    {c.delta ? <Delta delta={c.delta} /> : null}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {grid.notes.map((n) => (
        <p key={n} className="juli-top__detail">
          {n}
        </p>
      ))}
    </>
  );
}

/** U4a: one data answer that is not a number tile (a list, a day series, a channel split). */
export function DataAnswer({ data, platform }: { readonly data: JuliDataAnswerData; readonly platform: JuliPlatform }) {
  if (data.empty) return null; // #110 rule 7: no box that only says there is nothing
  return (
    <section className={`juli-data juli-data--${data.kind}`} aria-label={data.title_vi}>
      {data.kind === "metric_total" ? <Tiles tiles={[data]} /> : null}
      {data.kind === "top_products" ? <RowsTable data={data} platform={platform} first="Tên" ranked /> : null}
      {data.kind === "metric_list" && gridOf(data) ? <GridTable data={data} grid={gridOf(data)!} platform={platform} /> : null}
      {data.kind === "metric_list" && !gridOf(data) ? (
        <RowsTable data={data} platform={platform} first="Chỉ số" ranked={false} />
      ) : null}
      {data.kind === "daily_trend" ? <DailyBars data={data} /> : null}
      {data.kind === "channel_breakdown" ? (
        <div className="juli-table-scroll">
          <table className="juli-table">
            <thead>
              <tr>
                <th scope="col">Kênh</th>
                <th scope="col" className="juli-right">
                  {data.title_vi.replace(/ theo kênh$/, "")}
                </th>
              </tr>
            </thead>
            <tbody>
              {(data.rows ?? []).map((row, i) => (
                <tr key={`${row.label_vi}-${i}`}>
                  <td>
                    {row.link ? <a href={juliHref(row.link, platform)}>{row.label_vi}</a> : row.label_vi}
                    {row.missing ? <span className="juli-miss">thiếu dữ liệu</span> : null}
                  </td>
                  <td className="juli-num juli-right">{row.value_vi}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}

/** The option a choice hands back to the input ("Khoảng khác", backend `windows.OTHER_PERIOD`). */
export const OTHER_VALUE = "other";

/** The name the platform gives a deleted product; never offered as a pick. */
export const DELETED_PRODUCT_NAME = "Không thể lấy thông tin sản phẩm do bị xóa";

/** U5a: one short question + buttons + "Khác…". */
export function NeedsChoice({
  data,
  interactive,
  templates,
  onChoose,
  onOther,
  onTemplate,
}: {
  readonly data: JuliNeedsChoiceData;
  readonly interactive: boolean;
  readonly templates: readonly JuliTemplate[];
  readonly onChoose: (item: string, option: JuliChoiceOption) => void;
  readonly onOther: () => void;
  readonly onTemplate: (template: JuliTemplate) => void;
}) {
  if (data.item === "template") {
    // Jev outage (J11): the options are the template keys; render them as the template buttons.
    return (
      <div className="juli-choice">
        <p className="juli-ask">{data.question_vi}</p>
        <div className="juli-opts" role="group" aria-label="Mẫu câu hỏi">
          {data.options.map((o) => {
            const template = templates.find((t) => t.key === o.value) ?? { key: o.value, label_vi: o.label_vi };
            return (
              <button key={o.value} type="button" className="juli-opt" disabled={!interactive} onClick={() => onTemplate(template)}>
                {template.label_vi}
              </button>
            );
          })}
        </div>
      </div>
    );
  }
  const stacked = data.item === "product";
  const options = data.item === "product" ? data.options.filter((o) => o.label_vi.trim() !== DELETED_PRODUCT_NAME) : data.options;
  return (
    <div className="juli-choice">
      <p className="juli-ask">{data.question_vi}</p>
      <div className={`juli-opts${stacked ? " juli-opts--stack" : ""}`} role="group" aria-label={data.question_vi}>
        {options.map((o) =>
          o.value === OTHER_VALUE ? (
            // owner #113: "Khoảng khác" hands the period back to the seller's own words
            <button key={o.value} type="button" className="juli-opt juli-opt--other" disabled={!interactive} onClick={onOther}>
              {o.label_vi}
            </button>
          ) : (
            <button key={o.value} type="button" className="juli-opt" disabled={!interactive} onClick={() => onChoose(data.item, o)}>
              {o.label_vi}
            </button>
          ),
        )}
        {options.some((o) => o.value === OTHER_VALUE) ? null : (
          <button type="button" className="juli-opt juli-opt--other" disabled={!interactive} onClick={onOther}>
            Khác…
          </button>
        )}
      </div>
    </div>
  );
}

/** U5b / U5c: fixed line + template buttons + the platform switch. */
export function Unsupported({
  data,
  templates,
  interactive,
  onTemplate,
  onSwitchPlatform,
}: {
  readonly data: JuliUnsupportedData;
  readonly templates: readonly JuliTemplate[];
  readonly interactive: boolean;
  readonly onTemplate: (template: JuliTemplate) => void;
  readonly onSwitchPlatform?: (platform: "tiktok" | "shopee") => void;
}) {
  const shown = data.templates.map((key) => templates.find((t) => t.key === key)).filter((t): t is JuliTemplate => Boolean(t));
  const switchTo = data.switch_platform;
  return (
    <div className="juli-choice">
      <p className="juli-ask">{data.text_vi}</p>
      <div className="juli-opts" role="group" aria-label="Mẫu câu hỏi">
        {switchTo && onSwitchPlatform ? (
          <button type="button" className="juli-opt juli-opt--primary" onClick={() => onSwitchPlatform(switchTo)}>
            {switchTo === "tiktok" ? "Chuyển sang shop TikTok" : "Chuyển sang shop Shopee"}
          </button>
        ) : null}
        {shown.map((t) => (
          <button key={t.key} type="button" className="juli-opt" disabled={!interactive} onClick={() => onTemplate(t)}>
            {t.label_vi}
          </button>
        ))}
      </div>
    </div>
  );
}
