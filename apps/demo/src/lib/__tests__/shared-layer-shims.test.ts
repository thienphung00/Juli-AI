import { describe, expect, it } from "vitest";

import * as oldCacheStore from "../cache/store";
import * as oldNumberFormat from "../number-format";
import * as oldVnFormat from "../vn-format";
import * as sharedCacheStore from "../../shared/cache/store";
import * as sharedNumberFormat from "../../shared/format/number-format";
import * as sharedVnFormat from "../../shared/format/vn-format";
import * as legalNote from "../../components/legal-consent-note";
import * as legalLib from "../privacy/legal";
import * as listingExtras from "../../components/planned-changes/listing-extras";
import * as fillJob from "../shopee-decisions/fill-job";
import * as optionCardFormat from "../../components/shopee-decisions/option-card/format";
import * as optionFormat from "../shopee-decisions/option-format";

/** Phase 2 Wave B (B2-1, B2-5): an old path is a re-export of the new module, so every name is the same object. */
function sameExports(oldMod: object, newMod: object): void {
  const names = Object.keys(newMod).sort();
  expect(names.length).toBeGreaterThan(0);
  expect(Object.keys(oldMod).sort()).toEqual(names);
  for (const n of names) {
    expect((oldMod as Record<string, unknown>)[n]).toBe((newMod as Record<string, unknown>)[n]);
  }
}

describe("shared layer shims keep module identity", () => {
  it("lib/number-format re-exports shared/format/number-format", () => sameExports(oldNumberFormat, sharedNumberFormat));
  it("lib/vn-format re-exports shared/format/vn-format", () => sameExports(oldVnFormat, sharedVnFormat));
  it("lib/cache/store re-exports shared/cache/store", () => sameExports(oldCacheStore, sharedCacheStore));
  it("components option-card/format re-exports lib/shopee-decisions/option-format", () => sameExports(optionCardFormat, optionFormat));
  it("the legal urls live in lib and the component re-exports them", () => {
    expect(legalNote.PRIVACY_POLICY_URL).toBe(legalLib.PRIVACY_POLICY_URL);
    expect(legalNote.TERMS_OF_SERVICE_URL).toBe(legalLib.TERMS_OF_SERVICE_URL);
  });
  it("fillJobHref lives in lib and listing-extras re-exports it", () => {
    expect(listingExtras.fillJobHref).toBe(fillJob.fillJobHref);
    expect(fillJob.fillJobHref({ id: "j1", open_path: "/x" })).toContain("#juli-fill=j1");
  });
});
