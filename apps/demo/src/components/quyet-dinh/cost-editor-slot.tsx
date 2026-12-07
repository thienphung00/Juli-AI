import type { ReactNode } from "react";

import type { AuthedOptions } from "../../lib/quyet-dinh/client-types";
import { createBuilderApi, DEMO_BUILDER_BASE } from "../../lib/shopee-decisions/builder-api";
import { CostEditor } from "../shop-inputs/cost-editor";

/**
 * The signed-in doors' cost editor (batch-1204 T6), handed to `QuyetDinhView` as a prop. It lives
 * in its own module so the view, which the signed-out sample also renders, never imports the
 * builder client's fetch call sites (`replay-module-graph.test.ts`).
 */
export function costEditorFor(auth: AuthedOptions): ReactNode {
  return <CostEditor api={createBuilderApi({ base: DEMO_BUILDER_BASE, token: auth.token, shopId: auth.shopId })} />;
}
