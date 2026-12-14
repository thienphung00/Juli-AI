import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { keepCacheOnUnmount } from "../../../../vitest.setup";
import { useResource } from "../../shopee-analytics/use-resource";
import { cachedKeys } from "../store";

/**
 * B10-frontend-cache-flake-audit: a test that unmounts a screen and renders the same key again
 * must not see the first render's answer (mega.test showed the editable copy of an approved card).
 * The harness clears the read cache on unmount; the second case proves the guard sees a leak.
 */

const KEY = "shop-guard|card|card-1";

function Probe({ answer }: { readonly answer: string }) {
  const r = useResource(() => new Promise<string>(() => undefined).then(() => answer), KEY);
  return <p data-testid="probe">{r.status === "ready" ? r.data : "loading"}</p>;
}

function Loaded({ answer }: { readonly answer: string }) {
  const r = useResource(() => Promise.resolve(answer), KEY);
  return <p data-testid="probe">{r.status === "ready" ? r.data : "loading"}</p>;
}

async function firstRenderThenRemount(): Promise<string> {
  const first = render(<Loaded answer="editable" />);
  await screen.findByText("editable");
  expect(cachedKeys()).toContain(KEY);
  first.unmount();
  // the second answer never arrives: whatever shows is from the cache or nothing
  render(<Probe answer="approved" />);
  return screen.getByTestId("probe").textContent ?? "";
}

describe("read cache between renders of one test", () => {
  it("unmount clears the cache: the same key rendered again does not show the first answer", async () => {
    expect(await firstRenderThenRemount()).toBe("loading");
    expect(cachedKeys()).not.toContain(KEY);
  });

  it("without the reset the first answer leaks into the second render (the guard catches this)", async () => {
    keepCacheOnUnmount();
    expect(await firstRenderThenRemount()).toBe("editable");
  });
});
