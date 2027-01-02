// The docs-only fast path in CI (ci-docs-only.mjs): which changes may skip pytest and the tool tests.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { docsOnly, readTests } from "./ci-docs-only.mjs";

const TESTS = 'GUIDE = REPO / "docs" / "setup-windows.md"';

test("notes under docs/ and at the root are docs-only", () => {
  assert.equal(docsOnly(["docs/follow-ups.md"], TESTS), true);
  assert.equal(docsOnly(["CHANGELOG.md", "PLAN.md", "docs/user/guide.md", "docs/notes.txt"], TESTS), true);
});

test("rules, code, config and other folders keep the full run", () => {
  for (const p of ["CLAUDE.md", "AGENTS.md", "GEMINI.md", "ARCHITECTURE.md", "README.md", ".claude/agents/reviewer.md", ".claude/skills/x/SKILL.md",
    ".github/workflows/ci.yml", "src/diagnoser/cli.py", "tools/ci-docs-only.mjs", "pyproject.toml",
    "docs/diagram.png", "requirements.txt", "phone/notes.md", "tests/notes.md", ".gitattributes"]) {
    assert.equal(docsOnly([p], TESTS), false, p);
  }
});

test("one non-note among notes keeps the full run", () => {
  assert.equal(docsOnly(["docs/follow-ups.md", "src/diagnoser/cli.py"], TESTS), false);
});

test("a doc a test reads keeps the full run", () => {
  assert.equal(docsOnly(["docs/setup-windows.md"], TESTS), false);
});

test("no changed files keeps the full run", () => {
  assert.equal(docsOnly([], TESTS), false);
});

test("the repo's own tests name the setup guide, so it is never fast-pathed", () => {
  const root = path.join(import.meta.dirname, "..");
  assert.equal(docsOnly(["docs/setup-windows.md"], readTests(root)), false);
  assert.equal(docsOnly(["docs/architecture/checklists.md"], readTests(root)), false);
  assert.equal(docsOnly(["docs/follow-ups.md"], readTests(root)), true);
});

test("the CLI reads NUL-separated names and prints the output line", () => {
  const script = path.join(import.meta.dirname, "ci-docs-only.mjs");
  const run = (input) => spawnSync(process.execPath, [script], { input, encoding: "utf8" }).stdout.trim();
  assert.equal(run("docs/follow-ups.md\0CHANGELOG.md\0"), "docs_only=true");
  assert.equal(run("docs/follow-ups.md\0src/x.py\0"), "docs_only=false");
  assert.equal(run(""), "docs_only=false");
});
