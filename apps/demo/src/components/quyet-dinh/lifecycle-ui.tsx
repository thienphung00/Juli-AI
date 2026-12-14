"use client";

import { useState } from "react";

import {
  OUTSIDE_FIELD_TEXT,
  formatDdMm,
  formatDdMmYyyy,
  parseDdMmYyyy,
  showReplan,
  type CardLifecycle,
} from "../../lib/quyet-dinh/lifecycle";
import type { ChipTone } from "../../lib/quyet-dinh/run-model";

/** Batch 9 (D418): the TikTok card lifecycle pieces of Quyết định. */

const STATE_TONE: Readonly<Record<string, ChipTone>> = {
  approved: "queue",
  scheduled: "queue",
  executing: "info",
  failed: "warn",
  executed: "ok",
  live: "ok",
  measuring: "info",
  measured: "ok",
  overdue: "warn",
  closed: "muted",
};

/**
 * The card's state label; on an overdue, replannable card an (unwired) "Sửa kế hoạch"; one short
 * line per seller change on TikTok before the start, beside Juli's planned value (Q114 / D420 F1).
 */
export function LifecycleBadge({ lifecycle }: { readonly lifecycle: CardLifecycle }) {
  return (
    <span className="qv-lifecycle" data-state={lifecycle.state} data-testid="lifecycle-badge">
      <span className={`qv-chip qv-tone--${STATE_TONE[lifecycle.state] ?? "muted"}`}>{lifecycle.state_label}</span>
      {showReplan(lifecycle) ? (
        <button className="qv-link" type="button">
          Sửa kế hoạch
        </button>
      ) : null}
      {(lifecycle.outside_changes ?? []).map((change) => (
        <span className="qv-lifecycle__outside" data-testid="lifecycle-outside" key={change.field}>
          {`${OUTSIDE_FIELD_TEXT[change.field] ?? change.field} · ${formatDdMm(change.at)}`}
          {change.field === "main_images" ? null : `: ${change.value ?? "—"} | Juli: ${change.planned ?? "—"}`}
        </span>
      ))}
    </span>
  );
}

/**
 * Duyệt's planned start, typed dd/mm/yyyy (default today). `onChange` gets "yyyy-mm-dd", or
 * null while the text is not a day on or after today.
 */
export function StartDatePicker({
  value,
  todayIso,
  onChange,
}: {
  readonly value: string;
  readonly todayIso: string;
  readonly onChange: (iso: string | null) => void;
}) {
  const [text, setText] = useState(() => formatDdMmYyyy(value));
  const iso = parseDdMmYyyy(text);
  const invalid = iso === null || iso < todayIso;
  return (
    <label className="qv-start">
      <span>Ngày bắt đầu</span>
      <input
        aria-invalid={invalid || undefined}
        aria-label="Ngày bắt đầu"
        inputMode="numeric"
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          const parsed = parseDdMmYyyy(next);
          onChange(parsed !== null && parsed >= todayIso ? parsed : null);
        }}
        placeholder="dd/mm/yyyy"
        value={text}
      />
    </label>
  );
}
