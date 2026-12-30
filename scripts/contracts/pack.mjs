#!/usr/bin/env node
// Builds the publish copy of packages/contracts (D440, D804, D829).
//
// The workspace keeps the name `@juli/contracts` (apps import it). The published package is
// `@thienphung00/contracts` on GitHub Packages; a consumer aliases it back:
//   "@juli/contracts": "npm:@thienphung00/contracts@^x.y.z"
//
// Usage: node scripts/contracts/pack.mjs [--build]
//   --build  recompile (tsc -p tsconfig.build.json) even if packages/contracts/build exists.
// Output: packages/contracts/publish/ (gitignored). Nothing is published here, and the
// generated package.json carries no token or auth line.
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const PUBLISH_NAME = "@thienphung00/contracts";
export const REGISTRY = "https://npm.pkg.github.com";
export const REPOSITORY_URL = "git+https://github.com/thienphung00/Juli-AI.git";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const pkgDir = join(root, "packages", "contracts");
const buildDir = join(pkgDir, "build");
const publishDir = join(pkgDir, "publish");

export function buildPublishManifest(source) {
  return {
    name: PUBLISH_NAME,
    version: source.version,
    description: "Shared typed contracts (execution, review, analytics, agent events).",
    type: "module",
    main: "./src/index.js",
    types: "./src/index.d.ts",
    exports: {
      ".": { types: "./src/index.d.ts", default: "./src/index.js" },
      "./web-client": { types: "./web-client/openapi.d.ts" },
    },
    files: ["src", "web-client", "seller-copy-banned-patterns.json"],
    publishConfig: { registry: REGISTRY },
    repository: { type: "git", url: REPOSITORY_URL, directory: "packages/contracts" },
  };
}

function main() {
  const source = JSON.parse(readFileSync(join(pkgDir, "package.json"), "utf8"));
  if (process.argv.includes("--build") || !existsSync(buildDir)) {
    rmSync(buildDir, { recursive: true, force: true });
    execFileSync("pnpm", ["exec", "tsc", "-p", "tsconfig.build.json"], {
      cwd: pkgDir,
      stdio: "inherit",
    });
  }
  if (!existsSync(join(buildDir, "src", "index.js"))) {
    throw new Error("build/src/index.js missing: tsc -p tsconfig.build.json did not emit JS");
  }
  rmSync(publishDir, { recursive: true, force: true });
  mkdirSync(publishDir, { recursive: true });
  cpSync(buildDir, publishDir, { recursive: true });
  // The generated web client (types only): `import type { paths } from "@juli/contracts/web-client"`.
  mkdirSync(join(publishDir, "web-client"), { recursive: true });
  cpSync(
    join(root, "contracts", "web-client", "openapi.ts"),
    join(publishDir, "web-client", "openapi.d.ts"),
  );
  writeFileSync(
    join(publishDir, "package.json"),
    JSON.stringify(buildPublishManifest(source), null, 2) + "\n",
  );
  console.log(`packed ${PUBLISH_NAME}@${source.version} -> ${publishDir}`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
