"use client";

/**
 * Step 5's frame (owner #128): the answer's figures laid out in the backend's blocks. Every figure
 * arrives formatted ("1,188,134 đ", "ROAS 3.99 (Shopee: 5.81)"): this component renders strings and
 * never computes one. A block of 3 or more rows is a table, fewer rows are bullets; the card list
 * links each row to its card; the assumptions are folded; an unknown block kind shows its text.
 */
import type { JuliFrameBlock, JuliFrameData } from "@juli/contracts";

import { cardHref } from "../../lib/juli/links";

/** A table from this many rows (owner #124 Q3); fewer rows read as bullets. */
export const TABLE_MIN_ROWS = 3;

export const KNOWN_KINDS = new Set([
  "facts",
  "per_order",
  "by_group",
  "options",
  "campaigns",
  "cards",
  "steps",
  "text",
  "assumptions",
  "slot",
]);

/** The anchor of a draft card in this answer (`CardBlock` carries the same id). */
export function cardAnchor(draftRef: string): string {
  return `juli-card-${draftRef}`;
}

/** Where a card row goes: a draft in this answer (its anchor), or an open card (Quyết định). */
export function cardRowHref(ref: string | null | undefined): string | null {
  if (!ref) return null;
  return /^JC-/.test(ref) ? cardHref(ref) : `#${cardAnchor(ref)}`;
}

/** A cell that is a figure (styling only: right-aligned, tabular digits). */
const FIGURE = /^[+−-]?[\d.,]+\s?(đ|%)?(\s.*)?$|^—$/;

function cellClass(cell: string, col: number): string | undefined {
  return col > 0 && FIGURE.test(cell.trim()) ? "juli-num" : undefined;
}

function bullet(row: readonly string[]): string {
  return row.filter((c) => c.trim() !== "").join(" · ");
}

function Rows({ block }: { readonly block: JuliFrameBlock }) {
  const rows = block.rows ?? [];
  if (rows.length === 0) return null;
  const refs = block.refs ?? [];
  const link = (i: number, text: string) => {
    const href = block.kind === "cards" ? cardRowHref(refs[i]) : null;
    return href ? (
      <a className="juli-frame__card-link" href={href}>
        {text}
      </a>
    ) : (
      text
    );
  };
  if (rows.length < TABLE_MIN_ROWS) {
    return (
      <ul className="juli-frame__bullets">
        {rows.map((row, i) => (
          <li key={i}>{link(i, bullet(row))}</li>
        ))}
      </ul>
    );
  }
  const header = (block.columns ?? []).some((c) => c.trim() !== "") ? block.columns : null;
  return (
    <div className="juli-table-scroll">
      <table className="juli-table">
        {header ? (
          <thead>
            <tr>
              {header.map((c, i) => (
                <th key={i} scope="col">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
        ) : null}
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => (
                <td key={j} className={cellClass(cell, j)}>
                  {j === 0 ? link(i, cell) : cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Lines({ lines }: { readonly lines: readonly string[] }) {
  if (lines.length === 0) return null;
  if (lines.length === 1) return <p className="juli-p">{lines[0]}</p>;
  return (
    <ul className="juli-frame__bullets">
      {lines.map((l, i) => (
        <li key={i}>{l}</li>
      ))}
    </ul>
  );
}

/** Every string of a block, as text: the fallback of a kind this client does not know. */
export function blockText(block: JuliFrameBlock): string[] {
  return [
    ...(block.rows ?? []).map(bullet),
    ...(block.lines ?? []),
    ...(block.note ? [block.note] : []),
  ].filter((s) => s !== "");
}

export function FrameBlock({ block }: { readonly block: JuliFrameBlock }) {
  if (!KNOWN_KINDS.has(block.kind)) {
    return (
      <section className="juli-frame__block" data-block={block.name} data-kind="unknown">
        <h4 className="juli-frame__title">{block.title}</h4>
        <Lines lines={blockText(block)} />
      </section>
    );
  }
  if (block.kind === "assumptions") {
    return (
      <details className="juli-frame__block juli-frame__assumptions" data-block={block.name}>
        <summary className="juli-frame__title">{block.title}</summary>
        <Lines lines={block.lines ?? []} />
      </details>
    );
  }
  if (block.kind === "slot") {
    return (
      <section className="juli-frame__block juli-frame__slot" data-block={block.name}>
        <h4 className="juli-frame__title">{block.title}</h4>
        <p className="juli-p">{(block.lines ?? []).join(" ")}</p>
      </section>
    );
  }
  return (
    <section className="juli-frame__block" data-block={block.name} data-kind={block.kind}>
      <h4 className="juli-frame__title">{block.title}</h4>
      <Rows block={block} />
      <Lines lines={block.lines ?? []} />
      {block.note ? <p className="juli-frame__note">{block.note}</p> : null}
    </section>
  );
}

export function Frame({ frame }: { readonly frame: JuliFrameData }) {
  if (frame.blocks.length === 0) return null;
  return (
    <div className="juli-frame" data-frame={frame.frame}>
      {frame.blocks.map((b, i) => (
        <FrameBlock key={`${b.name}-${i}`} block={b} />
      ))}
    </div>
  );
}
