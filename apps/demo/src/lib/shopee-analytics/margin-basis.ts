/**
 * The grey line under a product's Biên, for every Shopee screen that shows one (Sản phẩm, Luồng
 * sản phẩm, Ops "Xem như shop"). The backend's `margin_basis` is a key: "theo đơn thực tế" and
 * "chưa tính" are printed; the estimate key is never printed (owner #151: no "ước tính" on screens).
 */
export const MARGIN_BASIS_ESTIMATE = "ước tính";
export const MARGIN_BASIS_UNKNOWN = "chưa tính";

export function marginBasisHint(basis: string | null | undefined): string | null {
  const b = basis ?? MARGIN_BASIS_UNKNOWN;
  return b === MARGIN_BASIS_ESTIMATE ? null : b;
}

/** "chưa tính" when the margin has no basis or no number, else the number as given. */
export function marginKnown(basis: string | null | undefined, margin: number | null | undefined): boolean {
  return (basis ?? MARGIN_BASIS_UNKNOWN) !== MARGIN_BASIS_UNKNOWN && margin != null;
}
