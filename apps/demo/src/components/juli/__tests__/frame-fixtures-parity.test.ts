import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// The backend owns the Chat frame fixtures (the frames its step 5 emits);
// `contracts/parity/chat_frame_fixtures.json` is the backend side of this component folder's copy.
describe("frame-fixtures.json", () => {
  it("equals the backend's frames", () => {
    const here = JSON.parse(readFileSync(resolve(__dirname, "frame-fixtures.json"), "utf-8"));
    const backend = JSON.parse(
      readFileSync(resolve(__dirname, "../../../../../../contracts/parity/chat_frame_fixtures.json"), "utf-8"),
    );
    expect(here).toEqual(backend);
  });
});
