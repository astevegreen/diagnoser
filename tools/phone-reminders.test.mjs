// The check-in reminder (phone/Reminders.gs) beside phone/Code.gs, on stand-in Google services.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const read = (name) => readFileSync(new URL(`../phone/${name}`, import.meta.url), "utf8");
const CODE = read("Code.gs");
const REMINDERS = read("Reminders.gs");
const FORMS = { pa: "form-pa", pb: "form-pb" };
const OWNER = "owner@example.com";
const TEXT = "Time for a quick check-in";
const TODAY = "2026-12-15";  // 14 days after 1 December
const STARTED = "2026-12-01";

const response = (answers, more = {}) => ({
  version: 1, response_id: "r-1", submitted_at: `${STARTED}T14:00:00Z`, local_date: STARTED, email: "person@example.com", section: "med_change",
  profile: "pa", answers: { change: "start", item: "Zindle", ...answers }, ...more,
});

/** A Google account with the script in it. `state` outlives a run: properties, the clock, the mails, the folder. */
function account({ on = "pa", days = { pa: [TODAY] }, waiting = [], choices, reminders = true, code = CODE } = {}) {
  const props = { FORMS: JSON.stringify(FORMS), PHONE_FOLDER_ID: "phone", INBOX_FOLDER_ID: "inbox" };
  if (on !== null) props.REMINDERS = on;
  const state = { props, day: TODAY, hour: 9, mails: [], filled: 0, waiting, locked: false, address: OWNER, fail: null, written: [], triggers: [], onMail: null };
  state.choices = choices === undefined ? { items: {}, issues: {}, reminders: days } : choices;
  const iterate = (list) => { let n = 0; return { hasNext: () => n < list.length, next: () => list[n++] }; };
  const file = (text, trashed = false) => ({ isTrashed: () => trashed, getBlob: () => ({ getDataAsString: () => text }) });
  const folders = {
    inbox: { getFilesByName: () => iterate(state.choices ? [file(JSON.stringify(state.choices))] : []) },
    phone: {
      getFilesByName: () => iterate([]), createFile: (name, text) => state.written.push(JSON.parse(text)),
      getFiles: () => iterate(state.waiting.map((w) => (typeof w === "string" ? file(w) : file(JSON.stringify(w.body ?? w), w.trashed)))),
    },
  };
  const trigger = (name) => {
    const made = { create: () => state.triggers.push(name) };
    return { forForm: () => ({ onFormSubmit: () => made }), timeBased: () => ({ everyHours: () => made }) };
  };
  const world = {
    PropertiesService: { getScriptProperties: () => ({ getProperty: (k) => state.props[k] ?? null, setProperty: (k, v) => { state.props[k] = v; } }) },
    DriveApp: { getFolderById: (id) => folders[id], getRootFolder: () => ({ getOwner: () => ({ getEmail: () => state.address }) }) },
    FormApp: { ItemType: { LIST: 1, MULTIPLE_CHOICE: 2, CHECKBOX: 3, TEXT: 4 }, openById: () => { state.filled += 1; return { getItems: () => [] }; } },
    ScriptApp: { getProjectTriggers: () => [], newTrigger: trigger },
    Utilities: { formatDate: (_when, _zone, shape) => (shape === "H" ? String(state.hour) : state.day) },
    Session: { getScriptTimeZone: () => "Etc/UTC" },
    LockService: { getScriptLock: () => ({
      tryLock: () => (state.locked ? false : (state.locked = true)), releaseLock: () => { state.locked = false; },
    }) },
    MimeType: { PLAIN_TEXT: "text/plain" },
    MailApp: { sendEmail: (...mail) => {
      state.onMail?.();
      if (state.fail) throw new Error(state.fail);
      state.mails.push(mail);
    } },
  };
  vm.createContext(world);
  vm.runInContext(code, world);
  if (reminders) vm.runInContext(REMINDERS, world);
  state.run = () => world.refreshChoices();
  state.world = world;
  return state;
}

const sent = (options) => { const a = account(options); a.run(); return a.mails.length; };

test("a due day sends one generic mail, to the script's own account only", () => {
  const a = account({ waiting: [response({ item: "Secretol", reason: "zindle pain" })] });
  a.run();
  assert.deepEqual(a.mails, [[OWNER, TEXT, `${TEXT}.`]]);
});

test("the mail is never repeated: later runs, several starts, and a start imported after it was sent", () => {
  const a = account({ days: {}, waiting: [response({}), response({ item: "Other one" }, { response_id: "r-2" })] });
  a.run();
  a.hour = 10;
  a.run();
  a.waiting = [];  // the import moves both into Diagnoser's list, with the same day
  a.choices.reminders = { pa: [TODAY] };
  a.hour = 22;
  a.run();
  assert.equal(a.mails.length, 1);
  a.day = "2026-12-16";
  a.run();
  assert.equal(a.mails.length, 1);
  a.choices.reminders.pa.push("2026-12-20");
  a.day = "2026-12-20";
  a.run();
  assert.equal(a.mails.length, 2);
});

test("two runs at once send one mail", () => {
  const a = account();
  a.onMail = () => { a.onMail = null; a.run(); };  // a second run while the first is sending
  a.run();
  assert.equal(a.mails.length, 1);
  assert.equal(a.locked, false);
  const other = account();
  other.locked = true;
  other.run();
  assert.deepEqual([other.mails.length, other.props.REMINDER_LAST_DAY], [0, undefined]);
});

test("a day gone by or still ahead sends nothing, and nor does the night", () => {
  assert.equal(sent({ days: { pa: ["2026-12-14", "2026-12-16"] } }), 0);
  assert.equal(sent({ days: {}, waiting: [response({ date: "2026-11-30" })] }), 0);
  assert.equal(sent({ days: {}, waiting: [response({ date: "2026-12-20" })] }), 0);
  const early = account();
  early.hour = 8;
  early.run();
  assert.equal(early.mails.length, 0);
  early.hour = 23;  // the timer was late
  early.run();
  assert.equal(early.mails.length, 1);
});

test("it is off until REMINDERS names the person, and only that person's starts count", () => {
  for (const on of [null, "", "pc", "constructor", "PA"]) assert.equal(sent({ on }), 0, String(on));
  assert.equal(sent({ on: "pa", days: { pb: [TODAY] }, waiting: [response({}, { profile: "pb" })] }), 0);
  assert.equal(sent({ on: "pb", days: { pb: [TODAY] } }), 1);
  assert.equal(sent({ on: "pa, pb", days: { pa: [TODAY], pb: [TODAY] } }), 1);
  const a = account();
  delete a.props.REMINDERS;
  a.run();
  assert.equal(a.mails.length, 0);
});

test("a start on the phone counts before it is imported, by its own day or the day it was sent", () => {
  assert.equal(sent({ days: {}, waiting: [response({})] }), 1);
  assert.equal(sent({ days: {}, waiting: [response({ date: STARTED }, { local_date: "2026-12-05" })] }), 1);
  assert.equal(sent({ days: {}, waiting: [response({}, { local_date: undefined })] }), 1);  // an older script
  assert.equal(sent({ choices: null, waiting: [response({})] }), 1);  // nothing imported yet at all
  assert.equal(sent({ choices: { items: {} }, waiting: [response({})] }), 1);  // an older Diagnoser's file
  assert.equal(sent({ choices: { items: {} } }), 0);
});

test("a dose change, another section, an imported file in the bin and a broken file don't count", () => {
  const no = [response({ change: "dose" }), response({ change: "stop" }), response({}, { section: "checkin" }),
    { trashed: true, body: response({}) }, "{", "null", response({ date: "soon" })];
  assert.equal(sent({ days: {}, waiting: no }), 0);
  assert.equal(sent({ days: {}, waiting: ["{", response({})] }), 1);
});

test("a phone start stopped on the phone by then doesn't count; another person's or item's stop changes nothing", () => {
  const stop = (answers, more) => response({ change: "stop", item: "Other (type it)", other: " zindle ", ...answers }, { submitted_at: "2026-12-05T10:00:00Z", local_date: "2026-12-05", ...more });
  assert.equal(sent({ days: {}, waiting: [response({}), stop({})] }), 0);
  assert.equal(sent({ days: {}, waiting: [response({}), stop({ other: "else" })] }), 1);
  assert.equal(sent({ days: {}, waiting: [response({}), stop({}, { profile: "pb" })] }), 1);
  assert.equal(sent({ days: {}, waiting: [response({}), stop({}, { submitted_at: "2026-11-30T10:00:00Z" })] }), 1);  // before this start
});

test("a mail that fails comes after the Forms are filled, is reported, and isn't tried again", () => {
  const a = account();
  a.fail = "Authorization is required to perform that action.";
  assert.throws(a.run, /Authorization/);
  assert.equal(a.filled, 2);
  assert.equal(a.locked, false);
  a.fail = null;
  a.run();
  assert.equal(a.mails.length, 0);
  assert.equal(a.filled, 4);
});

test("a Form that can't be opened doesn't lose the day's mail, and is still reported", () => {
  const a = account();
  a.world.FormApp.openById = () => { throw new Error("No item with the given ID"); };
  assert.throws(a.run, /No item/);
  assert.throws(a.run, /No item/);
  assert.equal(a.mails.length, 1);
});

test("with no address for its own account it sends nothing and says so", () => {
  for (const address of ["", null]) {
    const a = account();
    a.address = address;
    assert.throws(a.run, /own address/);
    assert.equal(a.mails.length, 0);
  }
});

test("without the second file the Forms are filled, answers still arrive, and nothing can send mail", () => {
  const a = account({ reminders: false });
  delete a.world.MailApp;
  a.run();
  assert.deepEqual([a.filled, a.mails.length], [2, 0]);
  a.world.onFormSubmit({ source: { getId: () => "form-pa" }, response: {
    getItemResponses: () => [], getId: () => "r-9", getTimestamp: () => new Date("2026-12-01T14:00:00Z"), getRespondentEmail: () => "person@example.com" } });
  assert.equal(a.written.length, 1);
  // Google reads what a script may do from its code, comments included, so Code.gs must not name a mail service.
  assert.doesNotMatch(CODE, /MailApp|GmailApp|script\.send_mail/);
  assert.doesNotMatch(CODE + REMINDERS, /GmailApp|getActiveUser|getEffectiveUser/);
});

test("setup makes the triggers it always made, and none for the reminder", () => {
  const a = account({ on: null });
  a.world.setup();
  assert.deepEqual(a.triggers, ["onFormSubmit", "onFormSubmit", "refreshChoices"]);
});

test("testReminder sends the same mail now, leaves the day's own reminder alone, and refuses a wrong setting", () => {
  const a = account({ on: "pa,pb" });
  a.world.testReminder();
  assert.deepEqual(a.mails, [[OWNER, TEXT, `${TEXT}.`]]);
  assert.equal(a.props.REMINDER_LAST_DAY, undefined);
  for (const on of [null, "pa,pc"]) assert.throws(() => account({ on }).world.testReminder(), /REMINDERS/);
  const old = account({ code: CODE.replaceAll("fillForms_", "older_") });
  assert.throws(() => old.world.testReminder(), /Code\.gs/);
});

test("no address is written in the script", () => {
  assert.doesNotMatch(CODE + REMINDERS, /[\w.+-]+@[\w-]+\.\w+/);
});
