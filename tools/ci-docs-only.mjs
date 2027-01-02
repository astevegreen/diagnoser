// CI's docs-only fast path (owner, 4 Dec 2026, item H): a pull request that changes only notes skips pytest and the
// tool tests; the data path guard runs on every change regardless. CI pipes the change's file names in:
//   git diff --name-only --no-renames -z HEAD^1 HEAD | node tools/ci-docs-only.mjs
// and gets `docs_only=true` or `docs_only=false` on stdout, for $GITHUB_OUTPUT.
// A note is Markdown or text under docs/, or Markdown at the root (a root .txt may be tooling config). CLAUDE.md, AGENTS.md, GEMINI.md and ARCHITECTURE.md are rules, and README.md holds a list that a test compares, so they keep the full
// run, as does a doc under docs/ whose file name a Python test mentions (tests/test_setup_guide.py reads one).
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";

const NOTE = /\.(md|txt)$/i;
const RULES = new Set(["CLAUDE.md", "AGENTS.md", "GEMINI.md", "ARCHITECTURE.md", "README.md"]);

// True when every path is a note no test reads. No paths at all is not docs-only: run everything.
export function docsOnly(paths, testText) {
  if (paths.length === 0) return false;
  return paths.every((p) => {
    if (!NOTE.test(p)) return false;
    const parts = p.split("/");
    if (parts.length === 1) return p.toLowerCase().endsWith(".md") && !RULES.has(p);
    return parts[0] === "docs" && !testText.includes(parts.at(-1));
  });
}

// The text of every Python file under tests/, joined.
export function readTests(root) {
  const dir = path.join(root, "tests");
  return readdirSync(dir, { recursive: true })
    .filter((f) => f.endsWith(".py"))
    .map((f) => readFileSync(path.join(dir, f), "utf8"))
    .join("\n");
}

if (import.meta.main) {
  const paths = readFileSync(0, "utf8").split("\0").filter(Boolean);
  const root = path.join(import.meta.dirname, "..");
  console.log(`docs_only=${docsOnly(paths, readTests(root))}`);
}
