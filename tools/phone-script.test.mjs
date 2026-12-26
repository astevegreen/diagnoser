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

// ---- diaries ----

const DIARIES = [{ choice: "Zindle diary", help: "One entry each.", questions: [
  { title: "Zindle: None that day?", type: "ticks", help: "", choices: ["No zindle that day"] },
  { title: "Zindle: Date", type: "date", help: "Leave empty for today." }, { title: "Zindle: Time", type: "time", help: "" },
  { title: "Zindle: How bad?", type: "scale", help: "", low: 0, high: 10 }, { title: "Zindle: Kind", type: "choice", help: "", choices: ["Big, round", "Small"] },
  { title: "Zindle: Hours", type: "number", help: "", low: 0, high: 24 }, { title: "Zindle: Notes", type: "text", help: "", longest: 300 },
] }];

/** A Form that holds its items in order, as Google's does: new ones go last. */
function fakeForm(titles) {
  const items = [];
  const add = (kind, title = "") => {
    const it = { kind, title, required: null };
    const set = (key) => (v) => { it[key] = v; return it; };
    Object.assign(it, {
      getTitle: () => it.title, setTitle: set("title"), setHelpText: set("help"), setRequired: set("required"), getIndex: () => items.indexOf(it),
      setGoToPage: set("next"), setChoiceValues: set("values"), showOtherOption: set("other"), setBounds: (a, b) => { it.bounds = [a, b]; return it; },
      setValidation: set("rule"), getChoices: () => [...it.choices], createChoice: (value, page) => ({ getValue: () => value, page }), setChoices: set("choices"),
    });
    for (const [as, k] of [["PageBreak", "page"], ["Date", "date"], ["Time", "time"], ["Checkbox", "ticks"], ["MultipleChoice", "choice"], ["Scale", "scale"], ["Text", "text"]])
      it[`as${as}Item`] = () => { assert.equal(it.kind, k); return it; };
    items.push(it);
    return it;
  };
  const form = {
    items, getItems: (type) => items.filter((i) => !type || i.kind === type),
    moveItem: (from, to) => { assert.ok(to >= 0 && to < items.length); items.splice(to, 0, ...items.splice(from, 1)); },
    addPageBreakItem: () => add("page"), addDateItem: () => add("date"), addTimeItem: () => add("time"), addCheckboxItem: () => add("ticks"),
    addMultipleChoiceItem: () => add("choice"), addScaleItem: () => add("scale"), addTextItem: () => add("text"),
  };
  for (const [kind, title] of titles) add(kind, title);
  return form;
}

function withForm(form, { diaries = DIARIES, who = "pa" } = {}) {
  const world = load({ choices: diaries ? { diaries } : {} });
  const props = { FORMS: JSON.stringify({ pa: FORM_ID }), PHONE_FOLDER_ID: "phone", INBOX_FOLDER_ID: "inbox", DIARIES: who };
  const rule = { requireNumberBetween: (a, b) => ({ build: () => ["number", a, b] }), requireTextLengthLessThanOrEqualTo: (n) => ({ build: () => ["text", n] }) };
  world.PropertiesService = { getScriptProperties: () => ({ getProperty: (k) => props[k] }) };
  world.FormApp = { ItemType: { PAGE_BREAK: "page" }, PageNavigationType: { SUBMIT: "submit" }, openById: () => form, createTextValidation: () => rule };
  return world;
}

function oldForm() {
  const form = fakeForm([["choice", "What are you logging?"], ["page", "Check-in section"], ["text", "Issue"], ["page", "Quick note"], ["text", "Your quick note"]]);
  form.items[0].choices = [{ getValue: () => "Check-in", page: "kept" }];
  return form;
}

test("addDiaries adds the section, its questions in order and the choice, and a second run changes nothing", () => {
  const form = oldForm();
  withForm(form).addDiaries();
  const titles = form.items.map((i) => i.title);
  assert.deepEqual(titles.slice(5), ["Zindle diary", ...DIARIES[0].questions.map((q) => q.title)]);
  const [first, page] = [form.items[0], form.items[5]];
  assert.equal(page.next, "submit");  // so a quick note doesn't run on into the diary
  assert.deepEqual(first.choices.map((c) => [c.getValue(), c.page === page ? "diary" : c.page]), [["Check-in", "kept"], ["Zindle diary", "diary"]]);
  const by = (t) => form.items.find((i) => i.title === `Zindle: ${t}`);
  assert.deepEqual([by("How bad?").bounds, by("Hours").rule, by("Notes").rule], [[0, 10], ["number", 0, 24], ["text", 300]]);
  assert.ok(form.items.slice(6).every((i) => i.required === false));
  withForm(form).addDiaries();
  assert.deepEqual(form.items.map((i) => i.title), titles);
  assert.equal(first.choices.length, 2);
});

test("addDiaries finishes a run that stopped halfway, and puts a new question in its place", () => {
  const form = oldForm();
  const some = [{ ...DIARIES[0], questions: DIARIES[0].questions.filter((_q, n) => n !== 1 && n !== 4) }, { choice: "Other diary", questions: [{ title: "Other: Date", type: "date" }] }];
  withForm(form, { diaries: some }).addDiaries();
  form.items[0].choices.pop();
  withForm(form, { diaries: [DIARIES[0], some[1]] }).addDiaries();
  assert.deepEqual(form.items.slice(5).map((i) => i.title), ["Zindle diary", ...DIARIES[0].questions.map((q) => q.title), "Other diary", "Other: Date"]);
  assert.deepEqual(form.items[0].choices.map((c) => c.getValue()), ["Check-in", "Zindle diary", "Other diary"]);
});

test("addDiaries touches no Form that wasn't named, and says what is missing", () => {
  const form = oldForm();
  assert.throws(() => withForm(form, { who: "" }).addDiaries(), /DIARIES is not set/);
  assert.throws(() => withForm(form, { who: "pz" }).addDiaries(), /pz, which has no Form/);
  assert.throws(() => withForm(form, { diaries: null }).addDiaries(), /Update Diagnoser/);
  assert.equal(form.items.length, 5);
});

test("a diary's answers are sent whole under their titles, and no other section's are", () => {
  const sent = submit([["What are you logging?", "Zindle diary"], ["Issue", "left zindle"], ["Zindle: Kind", "Big, round"], ["Zindle: None that day?", ["a, b"]]]);
  assert.equal(sent.section, "Zindle diary");
  assert.deepEqual(sent.answers, { "Zindle: Kind": "Big, round", "Zindle: None that day?": ["a, b"] });
  assert.ok(sent.local_date && sent.local_time);
  const other = submit([["What are you logging?", "Check-in"], ["Issue", "left zindle"], ["Zindle: Kind", "Small"]]);
  assert.deepEqual(other.answers, { issue: "left zindle" });
});

test("addDiaries leads a choice left behind by a deleted section to the new one", () => {
  const form = oldForm();
  withForm(form).addDiaries();
  form.items.splice(5);
  withForm(form).addDiaries();
  assert.equal(form.items[0].choices.length, 2);
  assert.equal(form.items[0].choices[1].page, form.items[5]);
});
