"use client";

import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";

import { fmtVnd } from "../../lib/shop-inputs/format";
import { shopeeImageSrc } from "../../lib/shopee-analytics/image-src";
import type {
  BuilderApi,
  CostEditorData,
  CostEditorRow,
  CostPreviewRow,
  CostWarning,
  PickerProduct,
} from "../../lib/shopee-decisions/builder-api";
import { ProductSelect } from "../shopee-decisions/builder-p92/shared";

/**
 * T6: the cost row of Cài đặt › Thông số shop. The seller picks a product from the list, enters the
 * cost of ONE unit, and sees what the server makes of it (unit x pack factor). The cost is saved per
 * variation or for the whole product; deleting it returns the line to the assumed 1/3 of the price.
 * No id is ever typed. The numbers come from the server; nothing is computed here.
 */

type Level = "variation" | "product";

const PRODUCT_KEY = "__product__";
const PREVIEW_DELAY_MS = 250;

export const COST_WARNING_TEXT: Readonly<Record<CostWarning["code"], string>> = {
  ten_times: "Gấp khoảng 10 lần giá vốn đang lưu",
  at_or_above_price: "Giá vốn một đơn vị bán không thấp hơn giá niêm yết",
};

const SET_BY_LABEL: Readonly<Record<string, string>> = { seller: "Người bán", team: "Juli" };

/** Whole dong, with or without thousands separators ("10.200" = "10200"); null for anything else. */
export function parseCost(text: string): number | null {
  const t = text.trim().replace(/\s/g, "");
  if (!/^(\d+|\d{1,3}([.,]\d{3})+)$/.test(t)) return null;
  return Number(t.replace(/[.,]/g, ""));
}

function whenText(row: { readonly set_by: string | null; readonly set_by_user_id: string | null; readonly set_at: string | null }): string {
  if (!row.set_by || !row.set_at) return "";
  const [y, m, d] = row.set_at.slice(0, 10).split("-");
  const who = SET_BY_LABEL[row.set_by] ?? row.set_by;
  const user = row.set_by_user_id ? ` · ${row.set_by_user_id.slice(0, 8)}` : "";
  return `${who}${user} · ${d}/${m}/${y}`;
}

const box: CSSProperties = { border: "1px solid #e6e1e6", borderRadius: 10, padding: 12, display: "flex", flexDirection: "column", gap: 8 };
const line: CSSProperties = { display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" };

export function CostEditor({ api }: { readonly api: BuilderApi }) {
  const [products, setProducts] = useState<readonly PickerProduct[]>([]);
  const [itemId, setItemId] = useState("");
  const [level, setLevel] = useState<Level>("variation");
  const [data, setData] = useState<CostEditorData | null>(null);
  const [drafts, setDrafts] = useState<Readonly<Record<string, string>>>({});
  const [previews, setPreviews] = useState<Readonly<Record<string, CostPreviewRow>>>({});
  const [warnings, setWarnings] = useState<Readonly<Record<string, readonly CostWarning[]>>>({});
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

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
    setDrafts({});
    setPreviews({});
    setWarnings({});
    void load(id);
  };

  const variationOf = (key: string): string | null => (key === PRODUCT_KEY ? null : key);

  const onType = (key: string, text: string) => {
    setDrafts((d) => ({ ...d, [key]: text }));
    const unit = parseCost(text);
    if (timer.current) clearTimeout(timer.current);
    if (unit === null || !api.costPreview) return;
    timer.current = setTimeout(() => {
      api.costPreview?.(itemId, variationOf(key), unit).then(
        (r) => {
          setPreviews((p) => ({ ...p, ...Object.fromEntries(r.previews.map((row) => [row.variation_id, row])) }));
          setWarnings((w) => ({ ...w, [key]: r.warnings }));
        },
        () => setError("Giá vốn chưa hợp lệ."),
      );
    }, PREVIEW_DELAY_MS);
  };

  const save = async (key: string) => {
    const unit = parseCost(drafts[key] ?? "");
    if (unit === null || !api.saveCost) return;
    try {
      const saved = await api.saveCost(itemId, variationOf(key), unit);
      setWarnings((w) => ({ ...w, [key]: saved.warnings }));
      setDrafts((d) => Object.fromEntries(Object.entries(d).filter(([k]) => k !== key)));
      setPreviews({});
      setError(null);
      await load(itemId);
    } catch {
      setError("Không lưu được giá vốn.");
    }
  };

  const clear = async (key: string) => {
    if (!api.clearCost) return;
    try {
      await api.clearCost(itemId, variationOf(key));
      setWarnings((w) => ({ ...w, [key]: [] }));
      setError(null);
      await load(itemId);
    } catch {
      setError("Không xoá được giá vốn.");
    }
  };

  const picked = products.find((p) => p.item_id === itemId) ?? null;
  const image = shopeeImageSrc(picked?.image_url);

  const inputRow = (key: string, stored: number | null, actor: string, label: string) => {
    const draft = drafts[key];
    const shown = draft ?? (stored === null ? "" : String(stored));
    return (
      <div style={line}>
        <input
          aria-label={label}
          inputMode="numeric"
          onChange={(e) => onType(key, e.target.value)}
          placeholder="₫"
          style={{ width: 130 }}
          value={shown}
        />
        <button disabled={parseCost(draft ?? "") === null} onClick={() => void save(key)} type="button">
          Lưu
        </button>
        {stored !== null ? (
          <button onClick={() => void clear(key)} type="button">
            Xoá
          </button>
        ) : null}
        {actor ? <span className="sd-muted">{actor}</span> : null}
        {(warnings[key] ?? []).map((w) => (
          <span key={w.code + (w.variation_id ?? "")} role="alert" style={{ color: "#b45309" }}>
            {COST_WARNING_TEXT[w.code]}
          </span>
        ))}
      </div>
    );
  };

  const totalOf = (row: CostEditorRow): number | null => {
    const p = previews[row.variation_id];
    const editing = level === "product" ? drafts[PRODUCT_KEY] !== undefined : drafts[row.variation_id] !== undefined;
    return p && editing && p.applies ? p.total : row.total;
  };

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
      {data && level === "product" ? inputRow(PRODUCT_KEY, data.product_cost, whenText(data.product_cost_actor), "Giá vốn 1 đơn vị, cả sản phẩm") : null}
      {data
        ? data.variations.map((row) => {
            const key = row.variation_id;
            const total = totalOf(row);
            return (
              <div data-testid="cost-row" key={key || "default"} style={line}>
                <b>{row.name ?? "Mặc định"}</b>
                <span>×{row.pack_count}</span>
                <span data-testid="cost-total">{total === null ? "—" : fmtVnd(total)}</span>
                {level === "variation" && key !== ""
                  ? inputRow(key, row.cost_source === "variation" ? row.unit_cost : null, row.cost_source === "variation" ? whenText(row) : "", `Giá vốn 1 đơn vị, ${row.name ?? "Mặc định"}`)
                  : null}
              </div>
            );
          })
        : null}
    </section>
  );
}
