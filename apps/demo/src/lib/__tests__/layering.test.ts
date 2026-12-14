import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

import { describe, expect, it } from "vitest";

const SRC = path.resolve(__dirname, "../..");

function sources(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = path.join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name === "__tests__") continue;
      out.push(...sources(p));
    } else if (/\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name)) out.push(p);
  }
  return out;
}

/** Every module specifier of an import/export-from statement in a source file. */
function specifiers(file: string): string[] {
  const text = readFileSync(file, "utf8");
  return [...text.matchAll(/(?:from|import)\s*\(?\s*["']([^"']+)["']/g)].map((m) => m[1]);
}

function offenders(root: string, forbidden: readonly string[]): string[] {
  const bad: string[] = [];
  for (const f of sources(path.join(SRC, root))) {
    for (const s of specifiers(f)) {
      if (!s.startsWith(".")) continue;
      const target = path.relative(SRC, path.resolve(path.dirname(f), s)).split(path.sep)[0];
      if (forbidden.includes(target)) bad.push(`${path.relative(SRC, f)} -> ${s}`);
    }
  }
  return bad;
}

describe("layering (Phase 2 Wave B, B2-2 and B2-3)", () => {
  it("lib never imports components", () => {
    expect(offenders("lib", ["components"])).toEqual([]);
  });
  it("shared holds files and imports neither lib nor components", () => {
    expect(sources(path.join(SRC, "shared")).length).toBeGreaterThan(0);
    expect(offenders("shared", ["lib", "components"])).toEqual([]);
  });
});
