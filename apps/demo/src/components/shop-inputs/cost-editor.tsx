"use client";

import { useCallback, useEffect, useState, type CSSProperties } from "react";

import { fmtVnd } from "../../lib/shop-inputs/format";
import { shopeeImageSrc } from "../../lib/shopee-analytics/image-src";
import type {
  BuilderApi,
  CostEditorData,
  CostEditorRow,
  CostPreviewRow,
  PickerProduct,
} from "../../lib/shopee-decisions/builder-api";
import { ProductSelect } from "../shopee-decisions/builder-p92/shared";
import { slashDate } from "../../lib/vn-format";

/**
 * T6: the cost row of Cài đặt › Thông số shop. The seller picks a product from the list, enters the
 * cost of ONE unit, and sees what the server makes of it (unit x pack factor). The cost is saved per
 * variation, for several selected variations at once, or for the whole product; deleting it returns the line to the assumed 1/3 of the price.
 * No id is ever typed. The numbers come from the server; nothing is computed here.
 */

type Level = "variation" | "product";

const PREVIEW_DELAY_MS = 250;

/** D488: a variant with no pack word beside siblings that state one. */
const UNKNOWN_PACK = "unknown";
const UNKNOWN_LABEL = "Chưa rõ hệ số gói";

const SET_BY_LABEL: Readonly<Record<string, string>> = { seller: "Người bán", team: "Juli" };

/** Whole dong, with or without thousands separators ("10.200" = "10200"); null for anything else. */
export function parseCost(text: string): number | null {
  const t = text.trim().replace(/\s/g, "");
  if (!/^(\d+|\d{1,3}([.,]\d{3})+)$/.test(t)) return null;
  return Number(t.replace(/[.,]/g, ""));
}

function whenText(row: { readonly set_by: string | null; readonly set_by_user_id: string | null; readonly set_at: string | null }): string {
  if (!row.set_by || !row.set_at) return "";
  const who = SET_BY_LABEL[row.set_by] ?? row.set_by;
  const user = row.set_by_user_id ? ` · ${row.set_by_user_id.slice(0, 8)}` : "";
  return `${who}${user} · ${slashDate(row.set_at.slice(0, 10))}`;
}

const box: CSSProperties = { border: "1px solid #e6e1e6", borderRadius: 10, padding: 12, display: "flex", flexDirection: "column", gap: 8 };
const line: CSSProperties = { display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" };

/** What the row's button saves: the pack, the cost, or both. */
function saveLabel(pack: string | undefined, cost: string | undefined): string {
  const hasPack = (pack ?? "").trim() !== "";
  const hasCost = parseCost(cost ?? "") !== null;
  if (hasPack && hasCost) return "Lưu hệ số và giá vốn";
  return hasCost && !hasPack ? "Lưu giá vốn" : "Lưu hệ số";
}

export function CostEditor({ api }: { readonly api: BuilderApi }) {
  const [products, setProducts] = useState<readonly PickerProduct[]>([]);
  const [itemId, setItemId] = useState("");
  const [level, setLevel] = useState<Level>("variation");
  const [data, setData] = useState<CostEditorData | null>(null);
  const [text, setText] = useState("");
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [previews, setPreviews] = useState<Readonly<Record<string, CostPreviewRow>>>({});
  const [error, setError] = useState<string | null>(null);
  // D488: until the seller ticks or unticks a row, every row with a readable pack follows the typed cost
  const [touched, setTouched] = useState(false);
  const [totals, setTotals] = useState<Readonly<Record<string, string>>>({});
  const [packs, setPacks] = useState<Readonly<Record<string, string>>>({});
  const [rowCosts, setRowCosts] = useState<Readonly<Record<string, string>>>({});

  useEffect(() => {
    let live = true;
    api.products({ sort: "name", limit: 1000 }).then(
      (r) => live && setProducts(r.products ?? []),
      () => live && setError("Không tải được danh sách sản phẩm."),
    );
    return () => {
      live = false;
    };
  }, [api]);

  const load = useCallback(
    async (id: string) => {
      if (!id || !api.costRows) {
        setData(null);
        return;
      }
      try {
        setData(await api.costRows(id));
        setError(null);
      } catch {
        setData(null);
        setError("Không tải được giá vốn của sản phẩm này.");
      }
    },
    [api],
  );

  const pick = (id: string) => {
    setItemId(id);
    setText("");
    setSelected(new Set());
    setPreviews({});
    setTouched(false);
    setTotals({});
    setPacks({});
    setRowCosts({});
    void load(id);
  };

  const unit = parseCost(text);
  const readable = (data?.variations ?? [])
    .filter((r) => r.variation_id !== "" && r.pack_source !== UNKNOWN_PACK)
    .map((r) => r.variation_id);

  // D488 suggest: typing one unit cost pre-ticks every row with a readable pack (nothing is written)
  const typeCost = (value: string) => {
    setText(value);
    if (!touched && level === "variation" && parseCost(value) !== null) setSelected(new Set(readable));
  };
  const ids: readonly string[] | null = level === "product" ? null : [...selected];

  // The server's unit x pack of what is typed, for the selected variations (or the whole product).
  useEffect(() => {
    if (!itemId || unit === null || !api.costPreview || (level === "variation" && selected.size === 0)) return;
    let live = true;
    const timer = setTimeout(() => {
      api.costPreview?.(itemId, level === "product" ? null : [...selected], unit).then(
        (r) => live && setPreviews(Object.fromEntries(r.previews.map((row) => [row.variation_id, row]))),
        () => live && setError("Giá vốn chưa hợp lệ."),
      );
    }, PREVIEW_DELAY_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [api, itemId, level, selected, unit]);

  const save = async () => {
    if (unit === null || !api.saveCost) return;
    try {
      await api.saveCost(itemId, ids, unit);
      setText("");
      setPreviews({});
      setTouched(false);
      setError(null);
      await load(itemId);
    } catch {
      setError("Không lưu được giá vốn.");
    }
  };

  const clear = async () => {
    if (!api.clearCost) return;
    try {
      await api.clearCost(itemId, ids);
      setError(null);
      await load(itemId);
    } catch {
      setError("Không xoá được giá vốn.");
    }
  };

  const saveTotal = async (vid: string) => {
    const total = parseCost(totals[vid] ?? "");
    if (total === null || !api.saveCostTotal) return;
    try {
      await api.saveCostTotal(itemId, vid, total);
      setTotals((t) => ({ ...t, [vid]: "" }));
      setError(null);
      await load(itemId);
    } catch {
      setError("Không lưu được giá vốn.");
    }
  };

  // Q164 (a): a pack-unknown row takes its hệ số gói and its giá vốn together: the pack through the
  // existing pack_count rule first (so the cost reads x pack), then the unit cost for that variation.
  // Either one alone is still saved: nothing is refused because the other is empty.
  const savePack = async (vid: string) => {
    const raw = (packs[vid] ?? "").trim();
    const count = raw === "" ? null : Number(raw);
    const cost = parseCost(rowCosts[vid] ?? "");
    const packOk = count !== null && Number.isInteger(count) && count >= 1;
    if (!packOk && cost === null) return;
    try {
      if (packOk && api.savePack) await api.savePack(itemId, vid, count);
    } catch {
      setError("Không lưu được hệ số gói.");
      return;
    }
    try {
      if (cost !== null && api.saveCost) await api.saveCost(itemId, [vid], cost);
      setPacks((p) => ({ ...p, [vid]: "" }));
      setRowCosts((c) => ({ ...c, [vid]: "" }));
      setError(null);
      await load(itemId);
    } catch {
      setError("Không lưu được giá vốn.");
    }
  };

  const toggle = (vid: string) => {
    setTouched(true);
    setSelected((prev) => {
      const next = new Set(prev);
      if (!next.delete(vid)) next.add(vid);
      return next;
    });
  };

  const choosable = readable;
  const allChosen = choosable.length > 0 && choosable.every((v) => selected.has(v));

  const picked = products.find((p) => p.item_id === itemId) ?? null;
  const image = shopeeImageSrc(picked?.image_url);

  const totalOf = (row: CostEditorRow): number | null => {
    const p = previews[row.variation_id];
    const typed = unit !== null && (level === "product" || selected.has(row.variation_id));
    return p && typed && p.applies ? p.total : row.total;
  };

  const canClear = data
    ? level === "product"
      ? data.product_cost !== null
      : data.variations.some((r) => selected.has(r.variation_id) && r.cost_source === "variation")
    : false;
  const canSave = unit !== null && (level === "product" || selected.size > 0);

  return (
    <section aria-label="Giá vốn theo sản phẩm" data-testid="cost-editor" style={box}>
      <div style={line}>
        {/* eslint-disable-next-line @next/next/no-img-element -- a seller's own product image */}
        {image ? <img alt="" height={40} src={image} style={{ borderRadius: 6, objectFit: "cover" }} width={40} /> : null}
        <ProductSelect label="Sản phẩm" onChange={pick} products={products} value={itemId} />
        {data ? (
          <span role="group" aria-label="Phạm vi giá vốn">
            <button aria-pressed={level === "variation"} onClick={() => setLevel("variation")} type="button">
              Theo phân loại
            </button>
            <button aria-pressed={level === "product"} onClick={() => setLevel("product")} type="button">
              Cả sản phẩm
            </button>
          </span>
        ) : null}
      </div>
      {error ? <span role="alert">{error}</span> : null}
      {data && level === "variation" && choosable.length > 0 ? (
        <label style={line}>
          <input
            checked={allChosen}
            onChange={() => {
              setTouched(true);
              setSelected(allChosen ? new Set() : new Set(choosable));
            }}
            type="checkbox"
          />
          Chọn tất cả
        </label>
      ) : null}
      {data
        ? data.variations.map((row) => {
            const key = row.variation_id;
            const total = totalOf(row);
            const stored = row.cost_source === "variation" ? row.unit_cost : null;
            const unknown = row.pack_source === UNKNOWN_PACK;
            // an unsaved suggestion is greyed; what is stored is plain
            const suggested = unit !== null && !unknown && previews[key]?.applies === true && (level === "product" || selected.has(key));
            return (
              <div data-testid="cost-row" key={key || "default"} style={line}>
                {level === "variation" && key !== "" && !unknown ? (
                  <input aria-label={`Chọn ${row.name ?? "Mặc định"}`} checked={selected.has(key)} onChange={() => toggle(key)} type="checkbox" />
                ) : null}
                <b>{row.name ?? "Mặc định"}</b>
                {unknown ? (
                  <>
                    <span data-testid="pack-unknown">{UNKNOWN_LABEL}</span>
                    <input
                      aria-label={`Hệ số gói ${row.name ?? "Mặc định"}`}
                      inputMode="numeric"
                      onChange={(e) => setPacks((p) => ({ ...p, [key]: e.target.value }))}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") void savePack(key);
                      }}
                      style={{ width: 60 }}
                      value={packs[key] ?? ""}
                    />
                    <input
                      aria-label={`Giá vốn 1 đơn vị ${row.name ?? "Mặc định"}`}
                      inputMode="numeric"
                      onChange={(e) => setRowCosts((c) => ({ ...c, [key]: e.target.value }))}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") void savePack(key);
                      }}
                      placeholder="₫"
                      style={{ width: 110 }}
                      value={rowCosts[key] ?? ""}
                    />
                    <button onClick={() => void savePack(key)} type="button">
                      {saveLabel(packs[key], rowCosts[key])}
                    </button>
                    {row.unit_cost !== null ? <span className="sd-muted" data-testid="pack-needed">Cần hệ số gói</span> : null}
                  </>
                ) : (
                  <span>×{row.pack_count}</span>
                )}
                <span className={suggested ? "sd-muted" : undefined} data-testid="cost-total">
                  {total === null ? "—" : fmtVnd(total)}
                </span>
                {!unknown && key !== "" ? (
                  <input
                    aria-label={`Giá cả gói ${row.name ?? "Mặc định"}`}
                    inputMode="numeric"
                    onChange={(e) => setTotals((t) => ({ ...t, [key]: e.target.value }))}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void saveTotal(key);
                    }}
                    placeholder="₫"
                    style={{ width: 110 }}
                    value={totals[key] ?? ""}
                  />
                ) : null}
                {stored !== null ? <span className="sd-muted">{whenText(row)}</span> : null}
              </div>
            );
          })
        : null}
      {data ? (
        <div style={line}>
          <input
            aria-label="Giá vốn 1 đơn vị"
            inputMode="numeric"
            onChange={(e) => typeCost(e.target.value)}
            placeholder="₫"
            style={{ width: 130 }}
            value={text}
          />
          <button disabled={!canSave} onClick={() => void save()} type="button">
            Lưu
          </button>
          {canClear ? (
            <button onClick={() => void clear()} type="button">
              Xoá
            </button>
          ) : null}
          {level === "product" && data.product_cost !== null ? <span className="sd-muted">{whenText(data.product_cost_actor)}</span> : null}
        </div>
      ) : null}
    </section>
  );
}
