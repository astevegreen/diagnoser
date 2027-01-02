// The page script (serve/static/enhance.js) on a stand-in page: links in a task's result, and links into closed lists.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SCRIPT = readFileSync(new URL("../src/diagnoser/serve/static/enhance.js", import.meta.url), "utf8");

function node(tagName, more = {}) {
  return {
    tagName, dataset: {}, children: [], parentElement: null, scrolled: 0,
    setAttribute() {},
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren(...c) { this.children = c; },
    querySelector: () => null,
    querySelectorAll: () => [],
    scrollIntoView() { this.scrolled += 1; },
    ...more,
  };
}

function run({ ids = {}, card = null, status = null, hash = "", ok = true } = {}) {
  const on = { document: {}, window: {} };
  const location = { hash, pathname: "/setup" };
  const document = {
    readyState: "complete",
    getElementById: (id) => ids[id] ?? null,
    querySelector: () => card,
    querySelectorAll: () => [],
    createElement: (tag) => node(tag.toUpperCase()),
    createTextNode: (text) => ({ text }),
    addEventListener: (name, fn) => { on.document[name] = fn; },
  };
  const window = {
    location,
    setTimeout: (fn) => fn(),
    addEventListener: (name, fn) => { on.window[name] = fn; },
  };
  const fetch = async () => ({ ok, json: async () => status });
  vm.runInNewContext(SCRIPT, { document, window, fetch, FormData: class {}, URLSearchParams: class {} });
  return { on, location };
}

async function resultBanner(status) {
  const box = node("DIV");
  const card = node("DIV", { dataset: { statusUrl: "/setup/tasks/x/status" } });
  run({ card, status, ids: { "task-result-region": box } });
  await new Promise((done) => setImmediate(done));
  return box.children[0].children.map((c) => (c.tagName === "A" ? [c.href, c.textContent] : c.text));
}

test("a finished, cancelled or failed task's message links the phrases it was sent", async () => {
  const links = [{ text: "on Inventory", href: "/inventory#assign" }, { text: "Source map", href: "/sources" }];
  const text = "Assign <b> on Inventory; see Source map.";
  const want = ["Assign <b> ", ["/inventory#assign", "on Inventory"], "; see ", ["/sources", "Source map"], "."];
  assert.deepEqual(await resultBanner({ status: "completed", message: text, links }), want);
  assert.deepEqual(await resultBanner({ status: "cancelled", message: text, links }), want);
  assert.deepEqual(await resultBanner({ status: "failed", error: text, links }), want);
});

test("the live card on a form's own page passes the links too", () => {
  assert.equal(SCRIPT.match(/makeBanner\((?:st\.level \|\| )?"\w+", st\.(message|error) \|\| "[^"]+", st\.links\)/g).length, 6);
});

test("only an address on this site becomes a link", async () => {
  for (const href of ["https://example.com", "//example.com", "/\\example.com", "javascript:alert(1)"]) {
    const got = await resultBanner({ status: "completed", message: "Go on Setup.", links: [{ text: "on Setup", href }] });
    assert.deepEqual(got, ["Go on Setup."], href);
  }
});

test("a form refused before its task starts shows its buttons: to this site, or to a place on this page", async () => {
  const region = node("DIV", { classList: { contains: () => true } });
  const form = node("FORM", {
    dataset: { asyncTaskAction: "/setup/tasks/backup" }, nextElementSibling: region,
    closest: () => null, matches: (sel) => sel === "form[data-async-task-action]",
  });
  const hrefs = ["#backup", "/setup/backup/key", "#", "#a b", "//example.com", "/\\example.com", "https://example.com", "javascript:alert(1)"];
  const fixes = hrefs.map((href) => ({ label: href, href, method: "get" }));
  const { on } = run({ status: { error: "That folder isn't there.", fixes }, ok: false });
  on.document.submit({ target: form, preventDefault() {} });
  await new Promise((done) => setImmediate(done));
  assert.deepEqual(region.children.slice(1).map((a) => a.href), ["#backup", "/setup/backup/key"]);
});

async function nextButton(status, dataset = {}) {
  const box = node("DIV");
  const card = node("DIV", { dataset: { statusUrl: "/setup/tasks/x/status", ...dataset } });
  run({ card, status, ids: { "task-result-region": box } });
  await new Promise((done) => setImmediate(done));
  return box.children.slice(1).map((row) => [row.children[0].href, row.children[0].textContent, row.children[0].className]);
}

test("a finished task offers one button to go on with, on this site only, and not twice", async () => {
  const done = { status: "completed", message: "Done.", next_href: "/review/next", next_label: "Next: check what was read" };
  assert.deepEqual(await nextButton(done), [["/review/next", "Next: check what was read", "btn-link"]]);
  assert.deepEqual(await nextButton(done, { nextShown: "/review/next" }), []); // the page has it already
  // One that stopped early goes to what fixes it, even where the page already had a button to somewhere else.
  const stopped = { status: "failed", error: "None of the 3 papers were read.", next_href: "/setup#gemini-key", next_label: "Put in a new AI reader key" };
  const key = [["/setup#gemini-key", "Put in a new AI reader key", "btn-link"]];
  assert.deepEqual(await nextButton(stopped), key);
  assert.deepEqual(await nextButton(stopped, { nextShown: "/review/next" }), key);
  for (const next_href of ["", "https://example.com", "//example.com", "/\\example.com", "javascript:alert(1)"]) {
    assert.deepEqual(await nextButton({ ...done, next_href }), [], next_href);
  }
});

test("a task that starts shows the count it was sent, never 0 of 0", () => {
  assert.ok(!SCRIPT.includes("0 of 0"));
  assert.match(SCRIPT, /info\.progress_text \|\| "Starting/);
});

test("the task page shows the next step for how the task ended, without a reload", async () => {
  for (const [status, want] of [["completed", [false, true]], ["failed", [true, false]], ["cancelled", [true, false]]]) {
    const steps = ["completed", "failed cancelled"].map((taskWhen) => node("SPAN", { hidden: true, dataset: { taskWhen } }));
    const card = node("DIV", { dataset: { statusUrl: "/setup/tasks/x/status" }, querySelectorAll: () => steps });
    run({ card, status: { status }, ids: { "task-result-region": node("DIV") } });
    assert.deepEqual(steps.map((s) => s.hidden), [true, true]); // still running
    await new Promise((done) => setImmediate(done));
    assert.deepEqual(steps.map((s) => s.hidden), want, status);
  }
});

test("a link into a closed list opens it, on load, on a new hash and when clicked again", () => {
  const list = node("DETAILS", { open: false });
  const step = node("LI", { parentElement: list });
  const { on, location } = run({ ids: { step }, hash: "#step" });
  assert.equal(list.open, true);
  assert.equal(step.scrolled, 1);

  list.open = false;
  on.window.hashchange();
  assert.equal(list.open, true);

  list.open = false;
  const link = { hash: "#step", pathname: "/setup" };
  const click = () => on.document.click({ target: { closest: (sel) => (sel.startsWith("a[") ? link : null) } });
  click();
  assert.equal(list.open, true);

  list.open = false;
  location.hash = "#other"; // the browser moves to the new hash itself, and hashchange opens the list
  click();
  assert.equal(list.open, false);
});

test("a link to a Setup section opens the section's own closed box", () => {
  const box = node("DETAILS", { open: false });
  const section = node("SECTION", { querySelector: (sel) => (sel === ":scope > details.setup-disclosure" ? box : null) });
  run({ ids: { backup: section }, hash: "#backup" });
  assert.equal(box.open, true);
  assert.equal(section.scrolled, 1);
});
