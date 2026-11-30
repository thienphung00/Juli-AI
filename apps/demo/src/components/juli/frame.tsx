"use client";

/**
 * Step 5's frame (owner #128): the answer's figures laid out in the backend's blocks. Every figure
 * arrives formatted ("1,188,134 đ", "ROAS 3.99 (Shopee: 5.81)"): this component renders strings and
 * never computes one. #137 (approved mock 30/11): the lead arrives as the answer's text, above the
 * frame; a block with column headers is a headed table whatever its row count (a block without
 * headers: a table from 3 rows, bullets below); a block with `fold` sits under its link
 * ("Xem chi tiết"); a `cards` block is a list of cards linked to their card; the assumptions are
 * one plain line; an empty title is no heading; an unknown block kind shows its text.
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
  const headed = (block.columns ?? []).some((c) => c.trim() !== "");
  if (block.kind === "cards") return <CardRows block={block} />;
  if (rows.length < TABLE_MIN_ROWS && !headed) {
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

/** #137: each card row is a card: its first cell names it (linked), the rest is its status. */
function CardRows({ block }: { readonly block: JuliFrameBlock }) {
  const refs = block.refs ?? [];
  return (
    <ul className="juli-frame__cards">
      {(block.rows ?? []).map((row, i) => {
        const href = cardRowHref(refs[i]);
        const [name, ...rest] = row;
        return (
          <li key={i} className="juli-frame__card">
            {href ? (
              <a className="juli-frame__card-link" href={href}>
                {name}
              </a>
            ) : (
              <span className="juli-frame__card-name">{name}</span>
            )}
            {rest.filter((c) => c.trim() !== "").length > 0 ? (
              <span className="juli-frame__card-meta">{rest.filter((c) => c.trim() !== "").join(" · ")}</span>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function Title({ title }: { readonly title: string }) {
  return title ? <h4 className="juli-frame__title">{title}</h4> : null;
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

function BlockBody({ block }: { readonly block: JuliFrameBlock }) {
  if (block.kind === "slot") return <p className="juli-p">{(block.lines ?? []).join(" ")}</p>;
  return (
    <>
      <Rows block={block} />
      <Lines lines={block.lines ?? []} />
      {block.note ? <p className="juli-frame__note">{block.note}</p> : null}
    </>
  );
}

export function FrameBlock({ block }: { readonly block: JuliFrameBlock }) {
  if (!KNOWN_KINDS.has(block.kind)) {
    return (
      <section className="juli-frame__block" data-block={block.name} data-kind="unknown">
        <Title title={block.title} />
        <Lines lines={blockText(block)} />
      </section>
    );
  }
  if (block.kind === "assumptions" && !block.title) {
    // #137: one plain line, only when the backend sent one
    return (
      <p className="juli-frame__block juli-frame__assumption juli-p" data-block={block.name} data-kind="assumptions">
        {(block.lines ?? []).join(" ")}
      </p>
    );
  }
  if (block.kind === "assumptions" || block.fold) {
    return (
      <details className="juli-frame__block juli-frame__fold" data-block={block.name} data-kind={block.kind}>
        <summary className="juli-frame__title">{block.fold ?? block.title}</summary>
        {block.fold ? <Title title={block.title} /> : null}
        <BlockBody block={block} />
      </details>
    );
  }
  return (
    <section
      className={`juli-frame__block${block.kind === "slot" ? " juli-frame__slot" : ""}`}
      data-block={block.name}
      data-kind={block.kind}
    >
      <Title title={block.title} />
      <BlockBody block={block} />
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
