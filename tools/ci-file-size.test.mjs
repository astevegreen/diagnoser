// The size cap on new files in CI (ci-file-size.mjs): a new file over it fails, an old one that grew only warns.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { countLines, isSource, MAX_LINES, verdict } from "./ci-file-size.mjs";

const SCRIPT = path.join(import.meta.dirname, "ci-file-size.mjs");
const made = [];
after(() => made.forEach((dir) => rmSync(dir, { recursive: true, force: true, maxRetries: 3 })));

const body = (n, word = "line") => Array.from({ length: n }, (_, i) => `${word} ${i}\n`).join("");

function git(cwd, ...args) {
  const r = spawnSync("git", ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", ...args], { cwd, encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
}

function commit(dir, files) {
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
    writeFileSync(path.join(dir, name), text);
  }
  git(dir, "add", "-A");
  git(dir, "commit", "-q", "-m", "change");
}

// Run the script in a repository whose last commit turns `before` into `after` (moves happen first).
function run(before, changed, { moves = [], github = false } = {}) {
  const dir = mkdtempSync(path.join(os.tmpdir(), "file-size-"));
  made.push(dir);
  git(dir, "init", "-q");
  commit(dir, { "README.md": "x\n", ...before });
  for (const [from, to] of moves) git(dir, "mv", from, to);
  commit(dir, changed);
  const env = { ...process.env, GITHUB_ACTIONS: github ? "true" : "" };
  return spawnSync(process.execPath, [SCRIPT], { cwd: dir, encoding: "utf8", env });
}

test("a new source file over the cap fails, named with its line count", () => {
  const r = run({}, { "src/big.py": body(MAX_LINES + 1) });
  assert.equal(r.status, 1, r.stderr);
  assert.match(r.stdout, /^error: src\/big\.py is new and has 601 lines/);
});

test("a new source file at the cap passes, and so does a long file that isn't source", () => {
  const r = run({}, { "src/fits.py": body(MAX_LINES), "docs/long.md": body(900), "tests/recordings/long.json": body(900) });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^no new source file is over 600 lines/);
});

test("an old file over the cap that grew only warns", () => {
  const r = run({ "src/old.py": body(700) }, { "src/old.py": body(703) });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^warning: src\/old\.py grew from 700 to 703 lines/);
});

test("a renamed file is not new, even when it changed a little", () => {
  const r = run({ "src/old.py": body(700) }, { "src/moved.py": body(702) }, { moves: [["src/old.py", "src/moved.py"]] });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^warning: src\/moved\.py grew from 700 to 702 lines/);
});

test("on GitHub the message is an annotation on the file", () => {
  const r = run({}, { "src/big.py": body(601) }, { github: true });
  assert.equal(r.status, 1, r.stderr);
  assert.match(r.stdout, /^::error file=src\/big\.py::src\/big\.py is new and has 601 lines/);
});

test("on GitHub a warning reads as written, commas included", () => {
  const r = run({ "src/old.py": body(700) }, { "src/old.py": body(703) }, { github: true });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^::warning file=src\/old\.py::src\/old\.py grew from 700 to 703 lines, over the 600 /);
});

test("a base git doesn't know is an error, never a pass", () => {
  const r = spawnSync(process.execPath, [SCRIPT, "no-such-base"], { cwd: import.meta.dirname, encoding: "utf8" });
  assert.equal(r.status, 2);
  assert.match(r.stderr, /merge-base/);
});

test("an old file that shrank or kept its length says nothing, and one that crossed the cap warns", () => {
  assert.equal(verdict("a.py", 700, 650), null);
  assert.equal(verdict("a.py", 700, 700), null);
  assert.equal(verdict("a.py", 590, 610).level, "warning");
});

test("lines are counted as an editor does", () => {
  assert.deepEqual(["", "a", "a\n", "a\nb"].map(countLines), [0, 1, 1, 2]);
});

test("source is code, pages and styles", () => {
  for (const f of ["src/a.py", "tools/a.mjs", "src/s/a.js", "phone/Code.gs", "src/t/a.html", "src/s/a.css", "tests/a.ps1", "Setup.cmd"]) assert.ok(isSource(f), f);
  for (const f of ["README.md", "uv.lock", "pyproject.toml", "a.json", ".github/workflows/ci.yml", "LICENSE"]) assert.ok(!isSource(f), f);
});
