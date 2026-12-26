// The brief preview's script (serve/static/brief-preview.js) on a stand-in page: Print says what should have happened.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SCRIPT = readFileSync(new URL("../src/diagnoser/serve/static/brief-preview.js", import.meta.url), "utf8");

test("Print shows its line first, then opens the print window, each time it is pressed", () => {
  const on = {};
  let press;
  const did = [];
  const button = { hidden: true, addEventListener: (_name, fn) => { press = fn; } };
  const line = { hidden: true };
  const document = {
    addEventListener: (_name, fn) => { on.ready = fn; },
    querySelectorAll: (what) => ({ "[data-print]": [button], "[data-printed]": [line] })[what],
  };
  const window = { print: () => did.push(`print, line ${line.hidden ? "hidden" : "shown"}`) };
  vm.runInNewContext(SCRIPT, { document, window, setTimeout: (fn) => fn() });
  on.ready();
  assert.deepEqual([button.hidden, line.hidden], [false, true]); // the button works here, and nothing is said before a press
  press();
  press();
  assert.deepEqual(did, ["print, line shown", "print, line shown"]);
});
