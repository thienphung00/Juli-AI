"use client";

import { useState, type ComponentPropsWithoutRef, type CSSProperties } from "react";

/**
 * A day field that always reads and writes dd/mm/yyyy. `<input type="date">` shows the day in the
 * browser's locale (mm/dd/yyyy on an English browser), which put 05/10 on screen as 10/05; the
 * value this field takes and gives stays ISO `YYYY-MM-DD`.
 */

const ISO = /^(\d{4})-(\d{2})-(\d{2})$/;
const VN = /^(\d{1,2})[/.\- ](\d{1,2})[/.\- ](\d{4})$/;

export function isoToDisplay(iso: string): string {
  const m = ISO.exec(iso);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : iso;
}

/** "05/10/2026" or "2026-10-05" → "2026-10-05"; anything else (or a day that does not exist) → null. */
export function parseDay(text: string): string | null {
  const t = text.trim();
  let y: number;
  let mo: number;
  let d: number;
  const iso = ISO.exec(t);
  const vn = VN.exec(t);
  if (iso) [y, mo, d] = [Number(iso[1]), Number(iso[2]), Number(iso[3])];
  else if (vn) [y, mo, d] = [Number(vn[3]), Number(vn[2]), Number(vn[1])];
  else return null;
  const probe = new Date(Date.UTC(y, mo - 1, d));
  if (probe.getUTCFullYear() !== y || probe.getUTCMonth() !== mo - 1 || probe.getUTCDate() !== d) return null;
  return `${String(y).padStart(4, "0")}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

export function DateField({
  value,
  onChange,
  style,
  ariaLabel,
  className,
  testId,
  inputProps,
}: {
  readonly value: string;
  readonly onChange: (iso: string) => void;
  readonly style?: CSSProperties;
  readonly ariaLabel?: string;
  readonly className?: string;
  readonly testId?: string;
  /** Extra attributes of the input (disabled, title, aria-invalid, data-*); never value / onChange / type. */
  readonly inputProps?: Omit<ComponentPropsWithoutRef<"input">, "value" | "onChange" | "type">;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      {...inputProps}
      aria-label={ariaLabel}
      data-testid={testId}
      className={className}
      inputMode="numeric"
      onBlur={() => setDraft(null)}
      onChange={(e) => {
        const raw = e.target.value;
        const iso = raw.trim() === "" ? "" : parseDay(raw);
        if (iso !== null) {
          setDraft(null);
          onChange(iso);
        } else {
          setDraft(raw);
        }
      }}
      placeholder="dd/mm/yyyy"
      style={style}
      type="text"
      value={draft ?? isoToDisplay(value)}
    />
  );
}

const ISO_TIME = /^(\d{4}-\d{2}-\d{2})[T ](\d{1,2}):(\d{2})$/;
const VN_TIME = /^(.+?)\s+(\d{1,2}):(\d{2})$/;

export function isoToDisplayTime(iso: string): string {
  const m = ISO_TIME.exec(iso);
  return m ? `${isoToDisplay(m[1]!)} ${m[2]!.padStart(2, "0")}:${m[3]}` : iso;
}

/** "09/12/2026 14:30" or "2026-12-09T14:30" -> "2026-12-09T14:30"; anything else (or a time that does not exist) -> null. */
export function parseDayTime(text: string): string | null {
  const t = text.trim();
  const m = ISO_TIME.exec(t) ?? VN_TIME.exec(t);
  if (!m) return null;
  const day = parseDay(m[1]!);
  const h = Number(m[2]);
  const min = Number(m[3]);
  if (day === null || h > 23 || min > 59) return null;
  return `${day}T${String(h).padStart(2, "0")}:${String(min).padStart(2, "0")}`;
}

/** Like DateField with a time: reads and writes dd/mm/yyyy HH:mm, the value stays the local ISO "YYYY-MM-DDTHH:mm". */
export function DateTimeField({
  value,
  onChange,
  style,
  ariaLabel,
  className,
  testId,
  inputProps,
}: {
  readonly value: string;
  readonly onChange: (iso: string) => void;
  readonly style?: CSSProperties;
  readonly ariaLabel?: string;
  readonly className?: string;
  readonly testId?: string;
  readonly inputProps?: Omit<ComponentPropsWithoutRef<"input">, "value" | "onChange" | "type">;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <input
      {...inputProps}
      aria-label={ariaLabel}
      data-testid={testId}
      className={className}
      inputMode="numeric"
      onBlur={() => setDraft(null)}
      onChange={(e) => {
        const raw = e.target.value;
        const iso = raw.trim() === "" ? "" : parseDayTime(raw);
        if (iso !== null) {
          setDraft(null);
          onChange(iso);
        } else {
          setDraft(raw);
        }
      }}
      placeholder="dd/mm/yyyy HH:mm"
      style={style}
      type="text"
      value={draft ?? isoToDisplayTime(value)}
    />
  );
}
