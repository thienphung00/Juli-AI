import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

import { afterEach, describe, expect, expectTypeOf, it, vi } from "vitest";

import type { components, paths } from "../../../../../../contracts/web-client/openapi";
import * as api from "../../../shared/api";
import { fetchSyncStatus, SYNC_STATUS_API_PATH, SyncStatusFetchError, type SyncStatus } from "../api-client";

/** Split Phase 2 Wave B (B1): the sync status read goes through the generated client. */

vi.mock("../../../shared/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../shared/api")>();
  return { ...actual, getJson: vi.fn(actual.getJson) };
});

const BODY: components["schemas"]["SyncStatusResponse"] = {
  state: "active",
  backfilling: false,
  history_days_done: 90,
  history_days_total: 90,
  data_through: "2026-11-19",
  late: false,
};

function fetchOf(payload: unknown, status = 200) {
  return vi.fn(async () => new Response(JSON.stringify(payload), { status }));
}

afterEach(() => vi.clearAllMocks());

describe("fetchSyncStatus through shared/api", () => {
  it("sends the same request as before, through the generated operation", async () => {
    const fetchImpl = fetchOf(BODY);
    await expect(fetchSyncStatus({ token: "t", shopId: "shop-1", fetchImpl })).resolves.toEqual(BODY);
    expect(api.getJson).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.getJson).mock.calls[0]?.[0]).toBe(SYNC_STATUS_API_PATH);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/v1/shops/me/sync-status");
    expect(init).toEqual({
      headers: { Accept: "application/json", Authorization: "Bearer t", "X-Shop-Id": "shop-1" },
      cache: "no-store",
    });
  });

  it("throws SyncStatusFetchError with the status on a refused call", async () => {
    const error = await fetchSyncStatus({ token: "t", shopId: "s", fetchImpl: fetchOf({ detail: "no" }, 503) }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(SyncStatusFetchError);
    expect((error as SyncStatusFetchError).status).toBe(503);
  });

  it("throws SyncStatusFetchError on a payload that is not a sync status", async () => {
    const error = await fetchSyncStatus({ token: "t", shopId: "s", fetchImpl: fetchOf({ state: "active" }) }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(SyncStatusFetchError);
    expect((error as SyncStatusFetchError).status).toBe(200);
  });
});

describe("generated SyncStatus type", () => {
  it("is the shape the status line reads, and the path is a generated one", () => {
    expectTypeOf<components["schemas"]["SyncStatusResponse"]>().toEqualTypeOf<{
      state: string;
      backfilling: boolean;
      history_days_done: number;
      history_days_total: number;
      data_through: string | null;
      late: boolean;
    }>();
    expectTypeOf<components["schemas"]["SyncStatusResponse"]>().toExtend<SyncStatus>();
    expectTypeOf<SyncStatus>().toExtend<components["schemas"]["SyncStatusResponse"]>();
    expectTypeOf(SYNC_STATUS_API_PATH).toExtend<keyof paths>();
    expect(SYNC_STATUS_API_PATH).toBe("/v1/shops/me/sync-status");
  });

  it("leaves no hand-written copy of the response shape in the web app", () => {
    const pattern = new RegExp(["interface", "SyncStatus\\b"].join("\\s+"));
    const root = resolve(__dirname, "../../..");
    const offenders: string[] = [];
    const walk = (dir: string) => {
      for (const name of readdirSync(dir)) {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) walk(path);
        else if (/\.tsx?$/.test(name) && pattern.test(readFileSync(path, "utf-8"))) offenders.push(path);
      }
    };
    walk(root);
    expect(offenders).toEqual([]);
  });
});
