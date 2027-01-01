// The size cap on new files (owner, 31 Dec 2026): a source file a pull request adds may have at most MAX_LINES lines.
// A file that was there before never fails: one over the cap that grew only warns, so a small fix never forces a split.
//   node tools/ci-file-size.mjs [base]    compare HEAD with where it left `base` (default HEAD^1, the base in CI)
// Exit codes: 0 fine or warnings only, 1 a new file is over the cap, 2 git couldn't compare.
import { spawnSync } from "node:child_process";

export const MAX_LINES = 600;
// Source is the code, pages and styles kept here, tests included. Docs, data, recordings and lock files have other endings.
const SOURCE = /\.(py|mjs|js|gs|html|css|ps1|cmd)$/i;

export const isSource = (file) => SOURCE.test(file);

// Lines as an editor counts them: a last line without a newline counts too.
export function countLines(text) {
  return text === "" ? 0 : text.split("\n").length - (text.endsWith("\n") ? 1 : 0);
}

// `git diff --name-status -z` as [{ status, before, file }]; a rename or copy lists its old path first.
export function parseChanges(out) {
  const parts = out.split("\0").filter(Boolean);
  const changes = [];
  while (parts.length) {
    const status = parts.shift()[0];
    const before = parts.shift();
    changes.push({ status, before, file: status === "R" || status === "C" ? parts.shift() : before });
  }
  return changes;
}

// What to say about one changed file, or null. `was` is its line count before, null when the file is new.
export function verdict(file, was, now) {
  if (now <= MAX_LINES) return null;
  if (was === null) return { level: "error", file, text: `${file} is new and has ${now} lines; a new source file may have at most ${MAX_LINES}. Split it.` };
  if (now > was) return { level: "warning", file, text: `${file} grew from ${was} to ${now} lines, over the ${MAX_LINES} a new file may have. Only a warning.` };
  return null;
}

function git(args, cwd) {
  const r = spawnSync("git", args, { cwd, encoding: "utf8", maxBuffer: 64 * 1024 * 1024, windowsHide: true });
  if (r.status !== 0) throw new Error(`git ${args[0]}: ${(r.stderr || r.error?.message || "failed").trim()}`);
  return r.stdout;
}

export function check(base = "HEAD^1", cwd = process.cwd()) {
  const from = git(["merge-base", base, "HEAD"], cwd).trim();
  const lines = (commit, file) => countLines(git(["show", `${commit}:${file}`], cwd));
  // -M, so a moved file is not a new one. Deleted files are left out.
  return parseChanges(git(["diff", "--name-status", "-z", "-M", "--diff-filter=AMR", from, "HEAD"], cwd))
    .filter((c) => isSource(c.file))
    .map((c) => verdict(c.file, c.status === "A" ? null : lines(from, c.before), lines("HEAD", c.file)))
    .filter(Boolean);
}

// GitHub shows `::error file=…::` lines on the pull request. It decodes `%`, CR and LF everywhere, but `:` and `,` only in
// the file name, so the message keeps those two as they are.
const encode = (s, chars) => s.replace(chars, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0")}`);
const annotation = ({ level, file, text }) => `::${level} file=${encode(file, /[%\r\n:,]/g)}::${encode(text, /[%\r\n]/g)}`;

if (import.meta.main) {
  try {
    const found = check(process.argv[2]);
    for (const f of found) console.log(process.env.GITHUB_ACTIONS ? annotation(f) : `${f.level}: ${f.text}`);
    if (!found.length) console.log(`no new source file is over ${MAX_LINES} lines`);
    process.exitCode = found.some((f) => f.level === "error") ? 1 : 0;
  } catch (err) {
    console.error(`ci-file-size: ${err.message}`);
    process.exitCode = 2;
  }
}
