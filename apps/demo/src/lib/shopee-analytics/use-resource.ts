"use client";

import { useEffect, useRef, useState } from "react";

import { cacheGeneration, kindOfKey, readCached, shareInflight, subscribeCache, writeCached, type ResourceKind } from "../cache/store";
import { refusalOf, type ApiRefusal } from "./client";

export type Resource<T> =
  | { readonly status: "loading" }
  | { readonly status: "ready"; readonly data: T }
  | { readonly status: "refused"; readonly refusal: ApiRefusal; readonly message: string; readonly error?: unknown };

/**
 * Loads one payload when `key` changes. A refusal (not a Shopee shop, no data, unknown product,
 * invalid window, failure) is a state of its own, never an empty page.
 *
 * batch-8 (tb4): stale-while-revalidate. `key` is shop + endpoint + params; a key seen before shows
 * its last answer at once and is refreshed behind it (same request, same numbers, only sooner). The
 * cache is cleared on a shop switch and on logout (`../cache/store`). A card write or a moved
 * `data_version` / `cards_version` makes the mounted resources of that kind refetch in place.
 * Identical concurrent loads share one request.
 */
export function useResource<T>(load: () => Promise<T>, key: string, kind: ResourceKind = kindOfKey(key)): Resource<T> {
  const [state, setState] = useState<{ key: string; value: Resource<T> } | null>(null);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });
  useEffect(() => {
    let live = true;
    const run = () => {
      const born = cacheGeneration();
      return shareInflight(`r|${key}`, () => loadRef.current())
        .then((data) => {
          // a shop switch or logout happened while this was on the wire: nothing of it may show
          if (!live || born !== cacheGeneration()) return;
          writeCached(key, data);
          setState({ key, value: { status: "ready", data } });
        })
        .catch((error: unknown) => {
          if (!live || born !== cacheGeneration()) return;
          setState({
            key,
            value: {
              status: "refused",
              refusal: refusalOf(error),
              message: error instanceof Error ? error.message : "",
              error,
            },
          });
        });
    };
    void run();
    const off = subscribeCache((event) => {
      if (!live) return;
      if (event.type === "invalidate" && event.kind === kind && kind !== "other") void run();
      if (event.type === "patch" && event.key === key) {
        const hit = readCached<T>(key);
        if (hit) setState({ key, value: { status: "ready", data: hit.data } });
      }
    });
    return () => {
      live = false;
      off();
    };
  }, [key, kind]);
  if (state && state.key === key) return state.value;
  const hit = readCached<T>(key);
  return hit ? { status: "ready", data: hit.data } : { status: "loading" };
}
