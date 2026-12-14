/**
 * The web app's typed API layer (split Phase 2 Wave B, D453): request and response types come
 * from `contracts/web-client/openapi.ts`, generated from the backend's OpenAPI document by
 * `scripts/contracts/producers/web_client.py`. Types only (`import type`), so nothing outside
 * apps/demo is bundled. To call another route, whitelist its operation in that producer.
 */
import type { paths } from "../../../../../contracts/web-client/openapi";

export type { components, operations, paths } from "../../../../../contracts/web-client/openapi";

type GetOperation<P extends keyof paths> = paths[P] extends { get: infer O } ? O : never;

/** Paths with a GET operation in the generated client. */
export type GetPath = { [P in keyof paths]: GetOperation<P> extends never ? never : P }[keyof paths];

/** The JSON body of a GET path's 200 response. */
export type GetResponse<P extends GetPath> =
  GetOperation<P> extends { responses: { 200: { content: { "application/json": infer B } } } } ? B : never;

export type ApiResult<T> =
  | { readonly ok: true; readonly status: number; readonly body: T }
  | { readonly ok: false; readonly status: number };

/**
 * GET a generated path as the signed-in seller for one shop: bearer + `X-Shop-Id`, never cached.
 * A non-ok status, or a body `isBody` rejects, comes back as `{ ok: false, status }`.
 */
export async function getJson<P extends GetPath>(
  path: P,
  options: {
    readonly token: string;
    readonly shopId: string;
    readonly isBody: (value: unknown) => value is GetResponse<P>;
    readonly fetchImpl?: typeof fetch;
  },
): Promise<ApiResult<GetResponse<P>>> {
  const { token, shopId, isBody, fetchImpl = fetch } = options;
  const response = await fetchImpl(path, {
    headers: { Accept: "application/json", Authorization: `Bearer ${token}`, "X-Shop-Id": shopId },
    cache: "no-store",
  });
  if (!response.ok) return { ok: false, status: response.status };
  const payload: unknown = await response.json();
  if (!isBody(payload)) return { ok: false, status: response.status };
  return { ok: true, status: response.status, body: payload };
}
