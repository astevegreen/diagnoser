// The phone Form's script (phone/Code.gs) on stand-in Google services: the check-in's warning-sign question.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SCRIPT = readFileSync(new URL("../phone/Code.gs", import.meta.url), "utf8");
const FORM_ID = "form-pa";
const SIGNS = { label: "Warning signs", help: "Read this first.", choices: ["Zindle pain, tightness or ache", "Zindle fever"] };

function checkbox(title) {
  const q = { title, choices: ["Option 1"], other: null, required: null, help: null };
  const set = (key) => (v) => { q[key] = JSON.parse(JSON.stringify(v)); return item; }  // the script's lists come from another realm;
  const item = {
    getTitle: () => title, asCheckboxItem: () => item, setChoiceValues: set("choices"), showOtherOption: set("other"),
    setRequired: set("required"), setHelpText: set("help"),
  };
  return { q, item };
}

function load({ choices = {}, boxes = [], written = [] } = {}) {
  const props = { FORMS: JSON.stringify({ pa: FORM_ID }), PHONE_FOLDER_ID: "phone", INBOX_FOLDER_ID: "inbox" };
  const file = { getBlob: () => ({ getDataAsString: () => JSON.stringify(choices) }) };
  const folders = {
    inbox: { getFilesByName: () => ({ hasNext: () => true, next: () => file }) },
    phone: { getFilesByName: () => ({ hasNext: () => false }), createFile: (name, text) => written.push([name, JSON.parse(text)]) },
  };
  const world = {
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => props[k] }) },
    DriveApp: { getFolderById: (id) => folders[id] },
    FormApp: {
      ItemType: { LIST: "list", MULTIPLE_CHOICE: "choice", CHECKBOX: "checkbox", TEXT: "text" },
      openById: () => ({ getItems: (type) => (type === "checkbox" ? boxes.map((b) => b.item) : []) }),
    },
    Utilities: { formatDate: () => "2026-11-20" },
    Session: { getScriptTimeZone: () => "Etc/UTC" },
    MimeType: { PLAIN_TEXT: "text/plain" },
  };
  vm.runInNewContext(SCRIPT, world);
  return world;
}

function submit(answers) {
  const written = [];
  const world = load({ written });
  world.onFormSubmit({
    source: { getId: () => FORM_ID },
    response: {
      getItemResponses: () => answers.map(([title, value]) => ({ getItem: () => ({ getTitle: () => title }), getResponse: () => value })),
      getId: () => "r-1", getTimestamp: () => new Date("2026-11-20T14:30:00Z"), getRespondentEmail: () => "person@example.com",
    },
  });
  assert.equal(written.length, 1);
  return written[0][1];
}

test("ticked warning signs are sent as a list, whole, and the other checkboxes still joined", () => {
  const sent = submit([["What are you logging?", "Check-in"], ["Issue", "left zindle"], [SIGNS.label, SIGNS.choices],
    ["What does it feel like? (character)", ["sharp", "burning"]]]);
  assert.equal(sent.section, "checkin");
  assert.deepEqual(sent.answers.signs, SIGNS.choices);
  assert.equal(sent.answers.character, "sharp, burning");
});

test("a Form without the question sends nothing about warning signs", () => {
  const sent = submit([["What are you logging?", "Check-in"], ["Issue", "left zindle"]]);
  assert.ok(!("signs" in sent.answers));
});

test("the timer fills the warning-sign question, optional and with no Other", () => {
  const signs = checkbox(SIGNS.label);
  const triggers = checkbox("What seemed to trigger or worsen it?");
  const checkin = { labels: { triggers: triggers.q.title }, choices: { triggers: ["stairs"] }, signs: SIGNS };
  load({ choices: { checkin }, boxes: [signs, triggers] }).refreshChoices();
  assert.deepEqual(signs.q, { title: SIGNS.label, choices: SIGNS.choices, other: false, required: false, help: SIGNS.help });
  assert.deepEqual([triggers.q.choices, triggers.q.other], [["stairs"], true]);
});

test("choices from an older Diagnoser leave the question as it is, and an older Form has none to fill", () => {
  const signs = checkbox(SIGNS.label);
  load({ choices: { checkin: { labels: {}, choices: {} } }, boxes: [signs] }).refreshChoices();
  assert.deepEqual([signs.q.choices, signs.q.help], [["Option 1"], null]);
  const triggers = checkbox("What seemed to trigger or worsen it?");
  load({ choices: { checkin: { labels: { triggers: triggers.q.title }, choices: { triggers: ["stairs"] }, signs: SIGNS } }, boxes: [triggers] }).refreshChoices();
  assert.deepEqual(triggers.q.choices, ["stairs"]);
});
